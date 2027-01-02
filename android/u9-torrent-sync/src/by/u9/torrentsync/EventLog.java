package by.u9.torrentsync;

import android.content.Context;
import android.content.SharedPreferences;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * Timestamped activity log shown on the main screen. Lines are appended to a private file that is
 * trimmed when it grows; every append bumps a counter in the shared preferences so an open
 * screen refreshes itself.
 */
final class EventLog {
    static final String KEY_REVISION = "log_revision";

    private static final String FILE_NAME = "sync.log";
    private static final long MAX_BYTES = 200 * 1024;
    private static final long KEEP_BYTES = 100 * 1024;
    private static final int TAIL_CHARS = 60_000;
    private static final Object LOCK = new Object();

    private static File file;
    private static SharedPreferences prefs;
    private static long revision;

    private EventLog() {
    }

    static void init(Context context) {
        synchronized (LOCK) {
            if (file != null) return;
            Context app = context.getApplicationContext();
            file = new File(app.getFilesDir(), FILE_NAME);
            prefs = app.getSharedPreferences(Store.PREFS, Context.MODE_PRIVATE);
            revision = prefs.getLong(KEY_REVISION, 0);
        }
    }

    static void add(String message) {
        synchronized (LOCK) {
            if (file == null) return;
            String stamp = new SimpleDateFormat("dd.MM HH:mm:ss", Locale.getDefault()).format(new Date());
            String line = stamp + "  " + message.replace('\n', ' ').replace('\r', ' ') + "\n";
            try {
                trimIfNeeded();
                try (FileOutputStream out = new FileOutputStream(file, true)) {
                    out.write(line.getBytes(StandardCharsets.UTF_8));
                }
            } catch (IOException ignored) {
                // Logging must never break syncing.
            }
            prefs.edit().putLong(KEY_REVISION, ++revision).apply();
        }
    }

    static String tail() {
        synchronized (LOCK) {
            if (file == null || !file.isFile()) return "";
            try (RandomAccessFile in = new RandomAccessFile(file, "r")) {
                long length = in.length();
                long start = Math.max(0, length - TAIL_CHARS * 2L);
                in.seek(start);
                byte[] bytes = new byte[(int) (length - start)];
                in.readFully(bytes);
                String text = new String(bytes, StandardCharsets.UTF_8);
                if (start > 0) {
                    int firstBreak = text.indexOf('\n');
                    if (firstBreak >= 0) text = text.substring(firstBreak + 1);
                }
                return text;
            } catch (IOException e) {
                return "";
            }
        }
    }

    private static void trimIfNeeded() throws IOException {
        if (!file.isFile() || file.length() <= MAX_BYTES) return;
        byte[] keep = new byte[(int) KEEP_BYTES];
        try (FileInputStream in = new FileInputStream(file)) {
            long skipped = in.skip(file.length() - KEEP_BYTES);
            if (skipped < 0) skipped = 0;
            int read = in.read(keep);
            keep = java.util.Arrays.copyOf(keep, Math.max(0, read));
        }
        String text = new String(keep, StandardCharsets.UTF_8);
        int firstBreak = text.indexOf('\n');
        if (firstBreak >= 0) text = text.substring(firstBreak + 1);
        try (FileOutputStream out = new FileOutputStream(file, false)) {
            out.write(text.getBytes(StandardCharsets.UTF_8));
        }
    }
}
