package by.u9.torrentsync;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.DocumentsContract;

import java.io.File;

/**
 * A destination folder known only by its path on shared storage. It is used on devices that have no
 * system folder chooser: the folder is found from where the user saved a placeholder file
 * (reserve.txt) or typed in by hand. Files are then written with plain file access.
 */
final class PathTarget {
    private PathTarget() {
    }

    /** Result of reading a folder out of a saved placeholder file. */
    static String fromSavedFile(ContentResolver resolver, Uri saved) {
        String path = null;
        if ("file".equals(saved.getScheme())) {
            path = fromAbsolute(saved.getPath());
        } else {
            path = fromDocumentId(saved);
            if (path == null) path = fromDataColumn(resolver, saved);
        }
        return path == null ? null : parentOf(path);
    }

    /** Turns text typed by the user ("Movies/Torrents" or "/storage/emulated/0/Movies") into {@code volume:path}. */
    static String fromTypedText(String text) {
        String trimmed = text.trim().replace('\\', '/');
        if (trimmed.isEmpty()) return null;
        if (trimmed.startsWith("/")) return fromAbsolute(trimmed);
        return "primary:" + clean(trimmed);
    }

    /** Human readable name, for example {@code Device storage/Movies/Torrents}. */
    static String describe(Context context, String target) {
        int colon = target.indexOf(':');
        String volume = colon >= 0 ? target.substring(0, colon) : "primary";
        String path = colon >= 0 ? target.substring(colon + 1) : target;
        return withRoot(context, volume, path);
    }

    static String withRoot(Context context, String volume, String path) {
        String root = "primary".equals(volume)
                ? Lang.get(context, R.string.volume_primary)
                : Lang.get(context, R.string.volume_other, volume);
        return path.isEmpty() ? root : root + "/" + path;
    }

    static File directory(String target) {
        int colon = target.indexOf(':');
        String volume = colon >= 0 ? target.substring(0, colon) : "primary";
        String path = colon >= 0 ? target.substring(colon + 1) : target;
        File root = "primary".equals(volume) ? Environment.getExternalStorageDirectory() : new File("/storage/" + volume);
        return path.isEmpty() ? root : new File(root, path);
    }

    /** Android 11+ only lets an app write anywhere on shared storage after "All files access" is granted. */
    static boolean needsAllFilesAccess() {
        return Build.VERSION.SDK_INT >= 30 && !Environment.isExternalStorageManager();
    }

    private static String fromDocumentId(Uri uri) {
        String id;
        try {
            id = DocumentsContract.getDocumentId(uri);
        } catch (RuntimeException e) {
            return null;
        }
        if (id == null) return null;
        if (id.startsWith("raw:")) return fromAbsolute(id.substring(4));
        int colon = id.indexOf(':');
        if (colon <= 0) return null;
        String volume = id.substring(0, colon);
        if (volume.equals("msf") || volume.equals("image") || volume.equals("video") || volume.equals("audio")
                || volume.equals("document")) {
            return null;
        }
        return volume + ":" + clean(id.substring(colon + 1));
    }

    @SuppressWarnings("deprecation")
    private static String fromDataColumn(ContentResolver resolver, Uri uri) {
        try (Cursor cursor = resolver.query(uri, new String[]{"_data"}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst() && cursor.getString(0) != null) {
                return fromAbsolute(cursor.getString(0));
            }
        } catch (RuntimeException ignored) {
            // Most providers do not expose real paths.
        }
        return null;
    }

    private static String fromAbsolute(String absolute) {
        if (absolute == null) return null;
        String[] primaryRoots = {"/storage/emulated/0/", "/sdcard/", "/storage/self/primary/", "/mnt/sdcard/"};
        for (String root : primaryRoots) {
            if (absolute.startsWith(root)) return "primary:" + clean(absolute.substring(root.length()));
        }
        if (absolute.startsWith("/storage/")) {
            String rest = absolute.substring("/storage/".length());
            int slash = rest.indexOf('/');
            if (slash > 0) return rest.substring(0, slash) + ":" + clean(rest.substring(slash + 1));
        }
        return null;
    }

    private static String parentOf(String target) {
        int colon = target.indexOf(':');
        String volume = target.substring(0, colon);
        String path = target.substring(colon + 1);
        int slash = path.lastIndexOf('/');
        return volume + ":" + (slash >= 0 ? path.substring(0, slash) : "");
    }

    private static String clean(String path) {
        StringBuilder out = new StringBuilder();
        for (String segment : path.split("/")) {
            if (segment.isEmpty() || segment.equals(".") || segment.equals("..")) continue;
            if (out.length() > 0) out.append('/');
            out.append(segment);
        }
        return out.toString();
    }
}
