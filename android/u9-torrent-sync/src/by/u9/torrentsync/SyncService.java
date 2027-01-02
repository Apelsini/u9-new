package by.u9.torrentsync;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.UriPermission;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.media.MediaScannerConnection;
import android.net.ConnectivityManager;
import android.net.NetworkInfo;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Environment;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.webkit.MimeTypeMap;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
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
 * (resuming interrupted files with HTTP ranges) into Download/u9-torrents, and then reports
 * each torrent as delivered so the server deletes it and starts the next one.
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

    @Override
    public void onCreate() {
        super.onCreate();
        store = new Store(this);
        EventLog.init(this);
        EventLog.add("Служба запущена: версия " + BuildInfo.VERSION_NAME + ", Android API " + Build.VERSION.SDK_INT
                + ", куда сохранять: " + targetDescription());
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID, getString(R.string.channel_name), NotificationManager.IMPORTANCE_LOW);
            getSystemService(NotificationManager.class).createNotificationChannel(channel);
        }
        Notification notification = buildNotification("Запуск…", -1);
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
                EventLog.add("«Проверить сейчас»: проверка или скачивание уже идёт, ждите его окончания.");
            } else {
                EventLog.add("«Проверить сейчас»: запускаю проверку.");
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
            String password = store.password();
            if (!store.hasCredentials() || password == null) {
                report("Войдите в приложение заново.", -1);
                stopSelf();
                return;
            }
            Api api = new Api(store.server(), store.username(), password);
            JSONObject response = fetchJobs(api);
            JSONArray jobs = response.getJSONArray("jobs");
            int pending = response.optInt("pending_on_server", 0);
            if (jobs.length() == 0) {
                String waiting = pending > 0 ? "На сервере качается торрентов: " + pending + ". " : "Готовых торрентов нет. ";
                report(waiting + "Проверено в " + now() + ".", -1);
                return;
            }
            if (store.unmeteredOnly() && isMetered()) {
                report("Готово торрентов: " + jobs.length() + ". Ждём Wi-Fi (проверено в " + now() + ").", -1);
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
            report("Все торренты перекачаны (" + now() + ").", -1);
        } catch (Api.HttpError e) {
            if (e.code == 401 || e.code == 403) {
                store.signOut();
                report(e.code == 401 ? "Логин или пароль больше не подходят. Войдите заново."
                        : "У учётной записи нет доступа к торрентам.", -1);
                stopSelf();
            } else {
                if (!e.detail.isEmpty()) EventLog.add("Подробности ответа " + e.code + ": " + e.detail);
                report("Сервер ответил " + e.code + " (" + now() + "). Повтор через минуту.", -1);
            }
        } catch (WaitingForUnmeteredNetwork e) {
            report("Сеть стала лимитной — скачивание приостановлено до Wi-Fi.", -1);
        } catch (Exception e) {
            report("Ошибка: " + describe(e) + " (" + now() + "). Повтор через минуту.", -1);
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
            EventLog.add("GET " + Api.JOBS + "?files=0 (попытка " + (attempt + 1) + " из " + delaysMs.length + ")");
            try {
                JSONObject response = api.getJson(Api.JOBS + "?files=0");
                EventLog.add("Ответ 200: готовых торрентов " + response.getJSONArray("jobs").length()
                        + ", на сервере ещё качается " + response.optInt("pending_on_server", 0));
                return response;
            } catch (Api.HttpError e) {
                EventLog.add("Ответ сервера: HTTP " + e.code);
                if (!e.isTransient() || lastAttempt) throw e;
            } catch (IOException e) {
                EventLog.add("Сетевая ошибка: " + describe(e));
                if (lastAttempt) throw e;
            }
        }
        throw new IOException("нет ответа");
    }

    private void processJob(Api api, JSONObject job) throws Exception {
        long jobId = job.getLong("id");
        String jobName = job.optString("name", "torrent-" + jobId);
        long total = Math.max(1, job.optLong("total_bytes", 1));
        JSONArray inlineFiles = job.optJSONArray("files");
        int fileCount = job.optInt("file_count", inlineFiles == null ? 0 : inlineFiles.length());
        EventLog.add("Торрент «" + jobName + "»: файлов " + fileCount + ", всего " + formatBytes(total)
                + ". Качаю по одному файлу из очереди.");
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
                String label = jobName + " — файл " + index + " из " + fileCount;
                File temp = downloadWithRetry(api, job, file, doneBytes, total, label);
                publish(temp, jobName, path);
                store.markFileDone(jobId, path);
                doneBytes += size;
                pause(300);
            }
            offset += page.length();
            if (inlineFiles != null || offset >= fileCount) break;
        }
        if (index < fileCount) {
            throw new IOException("получено файлов " + index + " из " + fileCount + ", торрент не закрываю");
        }
        try {
            api.getJson(job.getString("done_url"));
        } catch (Api.HttpError e) {
            if (e.code != 404) throw e;
        }
        store.clearJob(jobId);
        deleteRecursively(new File(workDir(), String.valueOf(jobId)));
        report("Торрент «" + jobName + "» перекачан, сервер его удалил.", -1);
    }

    private JSONArray fetchFilesPage(Api api, JSONObject job, int offset) throws Exception {
        String url = job.getString("files_url") + "?offset=" + offset + "&limit=50";
        long[] delaysMs = {0, 3_000, 10_000, 30_000};
        for (int attempt = 0; attempt < delaysMs.length; attempt++) {
            if (delaysMs[attempt] > 0) Thread.sleep(delaysMs[attempt]);
            boolean lastAttempt = attempt == delaysMs.length - 1;
            try {
                EventLog.add("GET список файлов, с позиции " + offset);
                return api.getJson(url).getJSONArray("files");
            } catch (Api.HttpError e) {
                EventLog.add("Ответ сервера: HTTP " + e.code + (e.detail.isEmpty() ? "" : " — " + e.detail));
                if (!e.isTransient() || lastAttempt) throw e;
            } catch (IOException e) {
                EventLog.add("Сетевая ошибка: " + describe(e));
                if (lastAttempt) throw e;
            }
        }
        throw new IOException("нет ответа");
    }

    /** One file at a time; a busy server or a proxy answering 413/5xx only delays this file, it is retried with growing pauses. */
    private File downloadWithRetry(Api api, JSONObject job, JSONObject file, long doneBytes, long total, String label)
            throws Exception {
        long[] delaysMs = {0, 5_000, 15_000, 45_000, 90_000};
        for (int attempt = 0; attempt < delaysMs.length; attempt++) {
            if (delaysMs[attempt] > 0) {
                EventLog.add("Повтор через " + delaysMs[attempt] / 1000 + " с: «" + file.getString("path") + "»");
                Thread.sleep(delaysMs[attempt]);
            }
            boolean lastAttempt = attempt == delaysMs.length - 1;
            try {
                return downloadFile(api, job, file, doneBytes, total, label);
            } catch (WaitingForUnmeteredNetwork e) {
                throw e;
            } catch (Api.HttpError e) {
                EventLog.add("Файл «" + file.getString("path") + "»: HTTP " + e.code
                        + (e.detail.isEmpty() ? "" : " — " + e.detail));
                if (!e.isTransient() || lastAttempt) throw e;
            } catch (IOException e) {
                EventLog.add("Файл «" + file.getString("path") + "»: " + describe(e));
                if (lastAttempt) throw e;
            }
        }
        throw new IOException("нет ответа");
    }

    private static void pause(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private File downloadFile(Api api, JSONObject job, JSONObject file, long doneBytes, long total, String label)
            throws Exception {
        long size = file.getLong("size");
        File temp = new File(new File(workDir(), String.valueOf(job.getLong("id"))),
                safeRelativePath(file.getString("path")) + ".part");
        File parent = temp.getParentFile();
        if (parent != null && !parent.isDirectory() && !parent.mkdirs()) {
            throw new IOException("Не удалось создать папку " + parent);
        }
        long have = temp.exists() ? temp.length() : 0;
        if (have > size) {
            temp.delete();
            have = 0;
        }
        if (have < size || !temp.exists()) {
            EventLog.add("Скачиваю «" + file.getString("path") + "» (" + formatBytes(size) + ")"
                    + (have > 0 ? ", докачка с " + formatBytes(have) : ""));
            boolean wholeBody = false;
            while (have < size && !wholeBody) {
                long chunkEnd = Math.min(size, have + chunkBytes) - 1;
                HttpURLConnection connection = api.open(file.getString("url"), have, chunkEnd);
                try {
                    int code = connection.getResponseCode();
                    boolean append;
                    if (code == HttpURLConnection.HTTP_PARTIAL) {
                        append = true;
                    } else if (code == HttpURLConnection.HTTP_OK) {
                        // The server ignored the range and sent the whole file.
                        append = false;
                        have = 0;
                        wholeBody = true;
                    } else if (code == 413 && chunkBytes > MIN_CHUNK_BYTES) {
                        chunkBytes = Math.max(MIN_CHUNK_BYTES, chunkBytes / 2);
                        EventLog.add("Сервер отклонил кусок (413), размер куска теперь " + formatBytes(chunkBytes));
                        continue;
                    } else {
                        throw Api.failure(connection, code);
                    }
                    try (InputStream in = connection.getInputStream();
                         OutputStream out = new FileOutputStream(temp, append)) {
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
                                report(label + "\n" + formatBytes(doneBytes + have) + " из " + formatBytes(total), permille);
                            }
                            if (nowMs - lastServerProgress >= SERVER_PROGRESS_MS) {
                                lastServerProgress = nowMs;
                                reportProgress(api, job, doneBytes + have);
                            }
                            if (nowMs - lastNetworkCheck >= 5_000) {
                                lastNetworkCheck = nowMs;
                                if (store.unmeteredOnly() && isMetered()) throw new WaitingForUnmeteredNetwork();
                                if (!store.hasCredentials()) throw new IOException("Выполнен выход");
                            }
                        }
                    }
                } finally {
                    connection.disconnect();
                }
            }
        }
        if (temp.length() != size) {
            throw new IOException("размер файла не совпал, докачаем");
        }
        EventLog.add("Файл скачан: «" + file.getString("path") + "»");
        reportProgress(api, job, doneBytes + size);
        return temp;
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
        if (tree != null) return TreeWriter.describe(Uri.parse(tree));
        String path = store.targetPath();
        return path != null ? PathTarget.describe(path) : "Download/" + FOLDER;
    }

    /** Moves a finished file into the picked folder, or into the public Download/u9-torrents/&lt;torrent&gt;/ folder. */
    private void publish(File temp, String jobName, String relativePath) throws IOException {
        String safeRelative = safeRelativePath(relativePath);
        int slash = safeRelative.lastIndexOf('/');
        String fileName = slash >= 0 ? safeRelative.substring(slash + 1) : safeRelative;
        String torrentFolder = safeSegment(jobName) + (slash >= 0 ? "/" + safeRelative.substring(0, slash) : "");
        String subFolder = FOLDER + "/" + torrentFolder;

        String tree = store.targetTree();
        if (tree != null) {
            Uri treeUri = Uri.parse(tree);
            if (!hasWriteGrant(treeUri)) {
                throw new IOException("доступ к папке «" + TreeWriter.describe(treeUri)
                        + "» потерян — выберите папку заново. Файл сохранён во временной папке приложения");
            }
            TreeWriter.copyInto(getContentResolver(), treeUri, torrentFolder, fileName, mimeType(fileName), temp);
            temp.delete();
            EventLog.add("Сохранён: " + TreeWriter.describe(treeUri) + "/" + torrentFolder + "/" + fileName);
            return;
        }

        String targetPath = store.targetPath();
        if (targetPath != null) {
            if (PathTarget.needsAllFilesAccess()
                    || (Build.VERSION.SDK_INT < 30
                    && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED)) {
                throw new IOException("нет доступа к памяти для папки «" + PathTarget.describe(targetPath)
                        + "» — разрешите доступ к файлам в настройках приложения. Файл сохранён во временной папке приложения");
            }
            File directory = new File(PathTarget.directory(targetPath), torrentFolder);
            if (!directory.isDirectory() && !directory.mkdirs()) {
                throw new IOException("не удалось создать папку " + directory);
            }
            File target = uniqueFile(directory, fileName);
            if (!temp.renameTo(target)) {
                try (InputStream in = new FileInputStream(temp); OutputStream out = new FileOutputStream(target)) {
                    copy(in, out);
                }
                temp.delete();
            }
            MediaScannerConnection.scanFile(this, new String[]{target.getAbsolutePath()}, null, null);
            EventLog.add("Сохранён: " + target.getAbsolutePath());
            return;
        }

        if (Build.VERSION.SDK_INT >= 29) {
            ContentResolver resolver = getContentResolver();
            ContentValues values = new ContentValues();
            values.put(MediaStore.MediaColumns.DISPLAY_NAME, fileName);
            values.put(MediaStore.MediaColumns.MIME_TYPE, mimeType(fileName));
            values.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/" + subFolder);
            values.put(MediaStore.MediaColumns.IS_PENDING, 1);
            Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
            if (uri == null) throw new IOException("Не удалось создать файл в Download");
            try {
                try (InputStream in = new FileInputStream(temp);
                     OutputStream out = resolver.openOutputStream(uri)) {
                    if (out == null) throw new IOException("Нет доступа к Download");
                    copy(in, out);
                }
                values.clear();
                values.put(MediaStore.MediaColumns.IS_PENDING, 0);
                resolver.update(uri, values, null, null);
            } catch (IOException e) {
                resolver.delete(uri, null, null);
                throw e;
            }
            temp.delete();
            EventLog.add("Сохранён: Download/" + subFolder + "/" + fileName);
            return;
        }

        File directory = null;
        if (checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED) {
            File candidate = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), subFolder);
            if (candidate.isDirectory() || candidate.mkdirs()) directory = candidate;
        } else {
            EventLog.add("Нет разрешения на доступ к памяти — сохраняю в папку приложения. Разрешите доступ или выберите папку.");
        }
        if (directory == null) {
            directory = new File(getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), subFolder);
            if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("Не удалось создать " + directory);
        }
        File target = uniqueFile(directory, fileName);
        if (!temp.renameTo(target)) {
            try (InputStream in = new FileInputStream(temp); OutputStream out = new FileOutputStream(target)) {
                copy(in, out);
            }
            temp.delete();
        }
        MediaScannerConnection.scanFile(this, new String[]{target.getAbsolutePath()}, null, null);
    }

    private File workDir() {
        File base = getExternalFilesDir(null);
        if (base == null) base = getFilesDir();
        return new File(base, "partial");
    }

    private boolean isMetered() {
        ConnectivityManager connectivity = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        if (connectivity == null) return true;
        NetworkInfo info = connectivity.getActiveNetworkInfo();
        return info == null || !info.isConnected() || connectivity.isActiveNetworkMetered();
    }

    private boolean hasWriteGrant(Uri treeUri) {
        for (UriPermission permission : getContentResolver().getPersistedUriPermissions()) {
            if (permission.getUri().equals(treeUri) && permission.isWritePermission()) return true;
        }
        return false;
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
                .setContentTitle(getString(R.string.app_name))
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

    private static File uniqueFile(File directory, String name) {
        File candidate = new File(directory, name);
        int dot = name.lastIndexOf('.');
        String stem = dot > 0 ? name.substring(0, dot) : name;
        String extension = dot > 0 ? name.substring(dot) : "";
        for (int counter = 2; candidate.exists(); counter++) {
            candidate = new File(directory, stem + " (" + counter + ")" + extension);
        }
        return candidate;
    }

    private static String mimeType(String fileName) {
        int dot = fileName.lastIndexOf('.');
        if (dot >= 0) {
            String type = MimeTypeMap.getSingleton()
                    .getMimeTypeFromExtension(fileName.substring(dot + 1).toLowerCase(Locale.ROOT));
            if (type != null) return type;
        }
        return "application/octet-stream";
    }

    private static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] buffer = new byte[256 * 1024];
        int read;
        while ((read = in.read(buffer)) != -1) out.write(buffer, 0, read);
    }

    private static void deleteRecursively(File file) {
        File[] children = file.listFiles();
        if (children != null) for (File child : children) deleteRecursively(child);
        file.delete();
    }

    static String formatBytes(long bytes) {
        if (bytes < 1024) return bytes + " Б";
        String[] units = {"КБ", "МБ", "ГБ", "ТБ"};
        double value = bytes;
        int unit = -1;
        do {
            value /= 1024;
            unit++;
        } while (value >= 1024 && unit < units.length - 1);
        return String.format(Locale.getDefault(), "%.1f %s", value, units[unit]);
    }

    private static String now() {
        return DateFormat.getTimeInstance(DateFormat.SHORT).format(new Date());
    }

    private static String describe(Exception e) {
        String message = e.getMessage();
        return message == null || message.isEmpty() ? e.getClass().getSimpleName() : message;
    }
}
