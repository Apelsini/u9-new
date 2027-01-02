package by.u9.torrentsync;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.NetworkInfo;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;
import android.webkit.MimeTypeMap;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.text.DateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Foreground service that polls u9.by every minute, downloads finished torrents file by file
 * (resuming interrupted files with HTTP ranges) straight into the folder the user picked, or into
 * Download/u9-torrents, and then reports each torrent as delivered so the server deletes it and
 * starts the next one.
 */
public final class SyncService extends Service {
    static final String ACTION_SYNC_NOW = "by.u9.torrentsync.SYNC_NOW";
    static final String FOLDER = "u9-torrents";

    private static final String CHANNEL_ID = "sync";
    private static final int NOTIFICATION_ID = 1;
    private static final long POLL_SECONDS = 60;
    private static final long UI_UPDATE_MS = 2_000;
    private static final long SERVER_PROGRESS_MS = 15_000;

    private static final class WaitingForUnmeteredNetwork extends IOException {
    }

    private final AtomicBoolean syncing = new AtomicBoolean(false);
    private static final long MIN_CHUNK_BYTES = 256 * 1024;
    /** Files are fetched in ranged pieces; the size shrinks when a proxy in front of the server answers 413. */
    private long chunkBytes = 8L * 1024 * 1024;
    private ScheduledExecutorService executor;
    private Store store;
    private long lastUiUpdate;
    private long lastServerProgress;

    static void start(Context context, String action) {
        Intent intent = new Intent(context, SyncService.class);
        if (action != null) intent.setAction(action);
        try {
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
        } catch (IllegalStateException ignored) {
            // Android 12+ refuses background starts in some cases; the next app launch or reboot restarts it.
        }
    }

    /** Text in the language currently chosen in the app (it can change while the service keeps running). */
    private String t(int id, Object... args) {
        return Lang.get(this, id, args);
    }

    @Override
    public void onCreate() {
        super.onCreate();
        store = new Store(this);
        EventLog.init(this);
        EventLog.add(t(R.string.log_service_started, BuildInfo.VERSION_NAME, Build.VERSION.SDK_INT, targetDescription()));
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID, t(R.string.channel_name), NotificationManager.IMPORTANCE_LOW);
            getSystemService(NotificationManager.class).createNotificationChannel(channel);
        }
        Notification notification = buildNotification(t(R.string.notification_starting), -1);
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
        executor = Executors.newSingleThreadScheduledExecutor();
        executor.scheduleWithFixedDelay(this::syncSafely, 0, POLL_SECONDS, TimeUnit.SECONDS);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (!store.hasCredentials()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (intent != null && ACTION_SYNC_NOW.equals(intent.getAction()) && executor != null) {
            if (syncing.get()) {
                EventLog.add(t(R.string.log_sync_now_busy));
            } else {
                EventLog.add(t(R.string.log_sync_now_start));
                executor.execute(this::syncSafely);
            }
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        if (executor != null) executor.shutdownNow();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void syncSafely() {
        if (!syncing.compareAndSet(false, true)) return;
        PowerManager.WakeLock wakeLock = null;
        WifiManager.WifiLock wifiLock = null;
        try {
            removeLegacyPartials();
            String password = store.password();
            if (!store.hasCredentials() || password == null) {
                report(t(R.string.status_sign_in_again), -1);
                stopSelf();
                return;
            }
            Api api = new Api(store.server(), store.username(), password);
            JSONObject response = fetchJobs(api);
            JSONArray jobs = response.getJSONArray("jobs");
            int pending = response.optInt("pending_on_server", 0);
            if (jobs.length() == 0) {
                report(pending > 0
                        ? t(R.string.status_idle_pending, pending, now())
                        : t(R.string.status_idle, now()), -1);
                return;
            }
            if (store.unmeteredOnly() && isMetered()) {
                report(t(R.string.status_waiting_wifi, jobs.length(), now()), -1);
                return;
            }
            PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
            wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "u9sync:download");
            wakeLock.setReferenceCounted(false);
            wakeLock.acquire(6 * 60 * 60 * 1000L);
            WifiManager wifi = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
            if (wifi != null) {
                wifiLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "u9sync:download");
                wifiLock.setReferenceCounted(false);
                wifiLock.acquire();
            }
            for (int i = 0; i < jobs.length(); i++) {
                processJob(api, jobs.getJSONObject(i));
            }
            report(t(R.string.status_all_done, now()), -1);
        } catch (Api.HttpError e) {
            if (e.code == 401 || e.code == 403) {
                store.signOut();
                report(e.code == 401 ? t(R.string.status_login_invalid) : t(R.string.status_no_access), -1);
                stopSelf();
            } else {
                if (!e.detail.isEmpty()) EventLog.add(t(R.string.log_response_details, e.code, e.detail));
                report(t(R.string.status_server_error, e.code, now()), -1);
            }
        } catch (WaitingForUnmeteredNetwork e) {
            report(t(R.string.status_metered), -1);
        } catch (Exception e) {
            report(t(R.string.status_error, describe(e), now()), -1);
        } finally {
            if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
            if (wifiLock != null && wifiLock.isHeld()) wifiLock.release();
            syncing.set(false);
        }
    }

    /** Asks for the ready torrents, retrying a few times when the server is busy or a proxy rejects the request. */
    private JSONObject fetchJobs(Api api) throws Exception {
        long[] delaysMs = {0, 4_000, 12_000};
        for (int attempt = 0; attempt < delaysMs.length; attempt++) {
            if (delaysMs[attempt] > 0) Thread.sleep(delaysMs[attempt]);
            boolean lastAttempt = attempt == delaysMs.length - 1;
            EventLog.add(t(R.string.log_get_jobs, Api.JOBS, attempt + 1, delaysMs.length));
            try {
                JSONObject response = api.getJson(Api.JOBS + "?files=0");
                EventLog.add(t(R.string.log_jobs_ok, response.getJSONArray("jobs").length(),
                        response.optInt("pending_on_server", 0)));
                return response;
            } catch (Api.HttpError e) {
                EventLog.add(t(R.string.log_http, e.code));
                if (!e.isTransient() || lastAttempt) throw e;
            } catch (IOException e) {
                EventLog.add(t(R.string.log_network_error, describe(e)));
                if (lastAttempt) throw e;
            }
        }
        throw new IOException(t(R.string.err_no_response));
    }

    private void processJob(Api api, JSONObject job) throws Exception {
        long jobId = job.getLong("id");
        String jobName = job.optString("name", "torrent-" + jobId);
        long total = Math.max(1, job.optLong("total_bytes", 1));
        JSONArray inlineFiles = job.optJSONArray("files");
        int fileCount = job.optInt("file_count", inlineFiles == null ? 0 : inlineFiles.length());
        EventLog.add(t(R.string.log_torrent_info, jobName, fileCount, Lang.bytes(this, total)));
        Set<String> done = store.doneFiles(jobId);
        long doneBytes = 0;
        int index = 0;
        int offset = 0;
        while (true) {
            JSONArray page = inlineFiles != null ? inlineFiles : fetchFilesPage(api, job, offset);
            if (page.length() == 0) break;
            for (int i = 0; i < page.length(); i++) {
                JSONObject file = page.getJSONObject(i);
                String path = file.getString("path");
                long size = file.getLong("size");
                index++;
                if (done.contains(path)) {
                    doneBytes += size;
                    continue;
                }
                String label = t(R.string.label_file_of, jobName, index, fileCount);
                downloadWithRetry(api, job, file, doneBytes, total, label);
                store.markFileDone(jobId, path);
                doneBytes += size;
                pause(300);
            }
            offset += page.length();
            if (inlineFiles != null || offset >= fileCount) break;
        }
        if (index < fileCount) {
            throw new IOException(t(R.string.err_files_incomplete, index, fileCount));
        }
        try {
            api.getJson(job.getString("done_url"));
        } catch (Api.HttpError e) {
            if (e.code != 404) throw e;
        }
        store.clearJob(jobId);
        report(t(R.string.status_torrent_done, jobName), -1);
    }

    private JSONArray fetchFilesPage(Api api, JSONObject job, int offset) throws Exception {
        String url = job.getString("files_url") + "?offset=" + offset + "&limit=50";
        long[] delaysMs = {0, 3_000, 10_000, 30_000};
        for (int attempt = 0; attempt < delaysMs.length; attempt++) {
            if (delaysMs[attempt] > 0) Thread.sleep(delaysMs[attempt]);
            boolean lastAttempt = attempt == delaysMs.length - 1;
            try {
                EventLog.add(t(R.string.log_get_files, offset));
                return api.getJson(url).getJSONArray("files");
            } catch (Api.HttpError e) {
                EventLog.add(e.detail.isEmpty()
                        ? t(R.string.log_http, e.code)
                        : t(R.string.log_http_detail, e.code, e.detail));
                if (!e.isTransient() || lastAttempt) throw e;
            } catch (IOException e) {
                EventLog.add(t(R.string.log_network_error, describe(e)));
                if (lastAttempt) throw e;
            }
        }
        throw new IOException(t(R.string.err_no_response));
    }

    /** One file at a time; a busy server or a proxy answering 413/5xx only delays this file, it is retried with growing pauses. */
    private void downloadWithRetry(Api api, JSONObject job, JSONObject file, long doneBytes, long total, String label)
            throws Exception {
        long[] delaysMs = {0, 5_000, 15_000, 45_000, 90_000};
        String path = file.getString("path");
        for (int attempt = 0; attempt < delaysMs.length; attempt++) {
            if (delaysMs[attempt] > 0) {
                EventLog.add(t(R.string.log_retry_in, delaysMs[attempt] / 1000, path));
                Thread.sleep(delaysMs[attempt]);
            }
            boolean lastAttempt = attempt == delaysMs.length - 1;
            try {
                downloadFile(api, job, file, doneBytes, total, label);
                return;
            } catch (WaitingForUnmeteredNetwork e) {
                throw e;
            } catch (Api.HttpError e) {
                EventLog.add(e.detail.isEmpty()
                        ? t(R.string.log_file_http, path, e.code)
                        : t(R.string.log_file_http_detail, path, e.code, e.detail));
                if (!e.isTransient() || lastAttempt) throw e;
            } catch (IOException e) {
                EventLog.add(t(R.string.log_file_error, path, describe(e)));
                if (lastAttempt) throw e;
            }
        }
        throw new IOException(t(R.string.err_no_response));
    }

    private static void pause(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    /**
     * Writes the file straight into its final place. Whatever an interrupted attempt already stored
     * there is kept and continued, so nothing is staged in the (possibly tiny) internal storage.
     */
    private void downloadFile(Api api, JSONObject job, JSONObject file, long doneBytes, long total, String label)
            throws Exception {
        long size = file.getLong("size");
        long jobId = job.getLong("id");
        String path = file.getString("path");
        Destination destination = Destination.create(this, store, jobId, job.optString("name", "torrent-" + jobId), path);
        long have = destination.existingBytes();
        if (have > size) have = 0;
        if (have < size) {
            EventLog.add(have > 0
                    ? t(R.string.log_downloading_resume, path, Lang.bytes(this, size), Lang.bytes(this, have))
                    : t(R.string.log_downloading, path, Lang.bytes(this, size)));
            store.markFileStarted(jobId, path);
            OutputStream out = null;
            try {
                boolean wholeBody = false;
                while (have < size && !wholeBody) {
                    long chunkStart = have;
                    long chunkEnd = Math.min(size, have + chunkBytes) - 1;
                    HttpURLConnection connection = api.open(file.getString("url"), have, chunkEnd);
                    try {
                        int code = connection.getResponseCode();
                        if (code == HttpURLConnection.HTTP_PARTIAL) {
                            if (out == null) out = destination.open(have > 0);
                        } else if (code == HttpURLConnection.HTTP_OK) {
                            // The server ignored the range and sent the whole file.
                            if (out != null) out.close();
                            out = destination.open(false);
                            have = 0;
                            wholeBody = true;
                        } else if (code == 413 && chunkBytes > MIN_CHUNK_BYTES) {
                            chunkBytes = Math.max(MIN_CHUNK_BYTES, chunkBytes / 2);
                            EventLog.add(t(R.string.log_chunk_413, Lang.bytes(this, chunkBytes)));
                            continue;
                        } else {
                            throw Api.failure(connection, code);
                        }
                        try (InputStream in = connection.getInputStream()) {
                            byte[] buffer = new byte[256 * 1024];
                            int read;
                            long lastNetworkCheck = SystemClock.elapsedRealtime();
                            while ((read = in.read(buffer)) != -1) {
                                out.write(buffer, 0, read);
                                have += read;
                                long nowMs = SystemClock.elapsedRealtime();
                                if (nowMs - lastUiUpdate >= UI_UPDATE_MS) {
                                    lastUiUpdate = nowMs;
                                    int permille = (int) Math.min(1000, (doneBytes + have) * 1000 / total);
                                    report(label + "\n" + t(R.string.progress_text,
                                            Lang.bytes(this, doneBytes + have), Lang.bytes(this, total)), permille);
                                }
                                if (nowMs - lastServerProgress >= SERVER_PROGRESS_MS) {
                                    lastServerProgress = nowMs;
                                    reportProgress(api, job, doneBytes + have);
                                }
                                if (nowMs - lastNetworkCheck >= 5_000) {
                                    lastNetworkCheck = nowMs;
                                    if (store.unmeteredOnly() && isMetered()) throw new WaitingForUnmeteredNetwork();
                                    if (!store.hasCredentials()) throw new IOException(t(R.string.err_logged_out));
                                }
                            }
                        }
                        if (!wholeBody && have == chunkStart) throw new IOException(t(R.string.err_no_response));
                    } finally {
                        connection.disconnect();
                    }
                }
                if (out != null) {
                    OutputStream finished = out;
                    out = null;
                    finished.close();
                }
            } finally {
                if (out != null) {
                    try {
                        out.close();
                    } catch (IOException ignored) {
                        // Bytes already written stay in place; the next attempt continues after them.
                    }
                }
            }
        }
        if (have != size) {
            throw new IOException(t(R.string.err_size_mismatch));
        }
        destination.finish();
        EventLog.add(t(R.string.log_file_done, path));
        EventLog.add(t(R.string.log_saved, destination.location()));
        reportProgress(api, job, doneBytes + size);
    }

    private void reportProgress(Api api, JSONObject job, long bytes) {
        try {
            api.getJson(job.getString("progress_url") + "?bytes=" + bytes);
        } catch (Exception ignored) {
            // Progress is informational; the download continues either way.
        }
    }

    /** Human readable destination: the picked folder, or Download/u9-torrents. */
    private String targetDescription() {
        String tree = store.targetTree();
        if (tree != null) return TreeWriter.describe(this, Uri.parse(tree));
        String path = store.targetPath();
        return path != null ? PathTarget.describe(this, path) : "Download/" + FOLDER;
    }

    /** Versions before 1.5 staged files in the app's own storage; that leftover can fill a small internal disk. */
    private void removeLegacyPartials() {
        File base = getExternalFilesDir(null);
        if (base == null) base = getFilesDir();
        File legacy = new File(base, "partial");
        if (!legacy.exists()) return;
        long freed = sizeOf(legacy);
        deleteRecursively(legacy);
        if (freed > 0) EventLog.add(t(R.string.log_legacy_cleanup, Lang.bytes(this, freed)));
    }

    private boolean isMetered() {
        ConnectivityManager connectivity = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        if (connectivity == null) return true;
        NetworkInfo info = connectivity.getActiveNetworkInfo();
        return info == null || !info.isConnected() || connectivity.isActiveNetworkMetered();
    }

    private void report(String text, int progressPermille) {
        if (progressPermille < 0) EventLog.add(text);
        store.setStatus(text, progressPermille);
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_ID, buildNotification(text, progressPermille));
    }

    @SuppressWarnings("deprecation")
    private Notification buildNotification(String text, int progressPermille) {
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        Intent open = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent content = PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE);
        String firstLine = text.contains("\n") ? text.substring(0, text.indexOf('\n')) : text;
        builder.setSmallIcon(R.drawable.ic_notify)
                .setContentTitle(t(R.string.app_name))
                .setContentText(firstLine)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(content)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false);
        if (progressPermille >= 0) builder.setProgress(1000, progressPermille, false);
        return builder.build();
    }

    static String safeSegment(String segment) {
        String cleaned = segment.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_").trim();
        if (cleaned.isEmpty() || cleaned.equals(".") || cleaned.equals("..")) cleaned = "_";
        return cleaned.length() > 120 ? cleaned.substring(0, 120) : cleaned;
    }

    static String safeRelativePath(String path) {
        StringBuilder out = new StringBuilder();
        for (String part : path.split("[/\\\\]")) {
            if (part.isEmpty()) continue;
            if (out.length() > 0) out.append('/');
            out.append(safeSegment(part));
        }
        return out.length() == 0 ? "_" : out.toString();
    }

    static String mimeType(String fileName) {
        int dot = fileName.lastIndexOf('.');
        if (dot >= 0) {
            String type = MimeTypeMap.getSingleton()
                    .getMimeTypeFromExtension(fileName.substring(dot + 1).toLowerCase(Locale.ROOT));
            if (type != null) return type;
        }
        return "application/octet-stream";
    }

    private static long sizeOf(File file) {
        long size = file.isFile() ? file.length() : 0;
        File[] children = file.listFiles();
        if (children != null) for (File child : children) size += sizeOf(child);
        return size;
    }

    private static void deleteRecursively(File file) {
        File[] children = file.listFiles();
        if (children != null) for (File child : children) deleteRecursively(child);
        file.delete();
    }

    private static String now() {
        return DateFormat.getTimeInstance(DateFormat.SHORT).format(new Date());
    }

    private static String describe(Exception e) {
        String message = e.getMessage();
        return message == null || message.isEmpty() ? e.getClass().getSimpleName() : message;
    }
}
