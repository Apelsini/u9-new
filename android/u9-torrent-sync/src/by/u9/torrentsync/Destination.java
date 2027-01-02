package by.u9.torrentsync;

import android.Manifest;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.UriPermission;
import android.content.pm.PackageManager;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.ParcelFileDescriptor;
import android.provider.MediaStore;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;

/**
 * Where one downloaded file is written. Bytes go straight to the final place (the folder the user
 * picked, or Download/u9-torrents) and never through the app's private storage, which on a TV box
 * can be far smaller than the file. An interrupted file is resumed by appending to what is already there.
 */
abstract class Destination {
    /** Bytes of this file already stored by an earlier attempt of the same download, 0 when starting fresh. */
    abstract long existingBytes();

    /** Opens the file for writing; {@code append} continues after {@link #existingBytes()}, otherwise it starts over. */
    abstract OutputStream open(boolean append) throws IOException;

    /** Called once all bytes are written. */
    abstract void finish() throws IOException;

    /** Human readable place of the file, for the log. */
    abstract String location();

    static Destination create(Context context, Store store, long jobId, String jobName, String relativePath)
            throws IOException {
        String safeRelative = SyncService.safeRelativePath(relativePath);
        int slash = safeRelative.lastIndexOf('/');
        String fileName = slash >= 0 ? safeRelative.substring(slash + 1) : safeRelative;
        String torrentFolder = SyncService.safeSegment(jobName) + (slash >= 0 ? "/" + safeRelative.substring(0, slash) : "");
        String mime = SyncService.mimeType(fileName);
        boolean resume = store.fileStarted(jobId, relativePath);

        String tree = store.targetTree();
        if (tree != null) {
            Uri treeUri = Uri.parse(tree);
            if (!hasWriteGrant(context, treeUri)) {
                throw new IOException(Lang.get(context, R.string.err_grant_lost, TreeWriter.describe(context, treeUri)));
            }
            return new TreeDestination(context, treeUri, torrentFolder, fileName, mime, resume);
        }

        String targetPath = store.targetPath();
        if (targetPath != null) {
            if (PathTarget.needsAllFilesAccess()
                    || (Build.VERSION.SDK_INT < 30
                    && context.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED)) {
                throw new IOException(Lang.get(context, R.string.err_no_storage_access, PathTarget.describe(context, targetPath)));
            }
            File directory = new File(PathTarget.directory(targetPath), torrentFolder);
            return new FileDestination(context, directory, fileName, resume);
        }

        String subFolder = SyncService.FOLDER + "/" + torrentFolder;
        if (Build.VERSION.SDK_INT >= 29) {
            return new MediaStoreDestination(context, store, jobId, relativePath, fileName, mime,
                    Environment.DIRECTORY_DOWNLOADS + "/" + subFolder);
        }

        File directory = null;
        if (context.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED) {
            directory = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), subFolder);
        } else {
            EventLog.add(Lang.get(context, R.string.log_no_permission));
        }
        if (directory == null) {
            directory = new File(context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), subFolder);
        }
        return new FileDestination(context, directory, fileName, resume);
    }

    private static boolean hasWriteGrant(Context context, Uri treeUri) {
        for (UriPermission permission : context.getContentResolver().getPersistedUriPermissions()) {
            if (permission.getUri().equals(treeUri) && permission.isWritePermission()) return true;
        }
        return false;
    }

    /** A plain file on shared storage (custom path, or the public Download folder before Android 10). */
    private static final class FileDestination extends Destination {
        private final Context context;
        private final File file;
        private final boolean resume;

        FileDestination(Context context, File directory, String fileName, boolean resume) throws IOException {
            this.context = context;
            this.resume = resume;
            if (!directory.isDirectory() && !directory.mkdirs()) {
                throw new IOException(Lang.get(context, R.string.err_mkdir, directory.getAbsolutePath()));
            }
            this.file = new File(directory, fileName);
        }

        @Override
        long existingBytes() {
            return resume && file.isFile() ? file.length() : 0;
        }

        @Override
        OutputStream open(boolean append) throws IOException {
            return new FileOutputStream(file, append);
        }

        @Override
        void finish() {
            MediaScannerConnection.scanFile(context, new String[]{file.getAbsolutePath()}, null, null);
        }

        @Override
        String location() {
            return file.getAbsolutePath();
        }
    }

    /** A file inside a folder picked with the system folder chooser (Storage Access Framework). */
    private static final class TreeDestination extends Destination {
        private final ContentResolver resolver;
        private final Uri treeUri;
        private final String torrentFolder;
        private final String fileName;
        private final TreeWriter.Entry entry;
        private final boolean resume;
        private final Context context;

        TreeDestination(Context context, Uri treeUri, String torrentFolder, String fileName, String mime, boolean resume)
                throws IOException {
            this.context = context;
            this.resolver = context.getContentResolver();
            this.treeUri = treeUri;
            this.torrentFolder = torrentFolder;
            this.fileName = fileName;
            this.resume = resume;
            this.entry = TreeWriter.locate(context, treeUri, torrentFolder, fileName, mime);
        }

        @Override
        long existingBytes() {
            return resume ? entry.size : 0;
        }

        @Override
        OutputStream open(boolean append) throws IOException {
            OutputStream out = resolver.openOutputStream(entry.uri, append ? "wa" : "wt");
            if (out == null) throw new IOException(Lang.get(context, R.string.err_no_folder_access));
            return out;
        }

        @Override
        void finish() {
        }

        @Override
        String location() {
            return TreeWriter.describe(context, treeUri) + "/" + torrentFolder + "/" + fileName;
        }
    }

    /** Download/u9-torrents on Android 10+: a pending MediaStore item, published when the file is complete. */
    private static final class MediaStoreDestination extends Destination {
        private final Context context;
        private final ContentResolver resolver;
        private final Store store;
        private final long jobId;
        private final String key;
        private final String relativePath;
        private final String fileName;
        private final Uri uri;
        private final long size;

        MediaStoreDestination(Context context, Store store, long jobId, String key, String fileName, String mime,
                              String relativePath) throws IOException {
            this.context = context;
            this.resolver = context.getContentResolver();
            this.store = store;
            this.jobId = jobId;
            this.key = key;
            this.relativePath = relativePath;
            this.fileName = fileName;
            Uri existing = null;
            long existingSize = 0;
            String saved = store.pendingUri(jobId, key);
            if (saved != null) {
                long length = sizeOf(Uri.parse(saved));
                if (length >= 0) {
                    existing = Uri.parse(saved);
                    existingSize = length;
                } else {
                    store.setPendingUri(jobId, key, null);
                }
            }
            if (existing == null) {
                ContentValues values = new ContentValues();
                values.put(MediaStore.MediaColumns.DISPLAY_NAME, fileName);
                values.put(MediaStore.MediaColumns.MIME_TYPE, mime);
                values.put(MediaStore.MediaColumns.RELATIVE_PATH, relativePath);
                values.put(MediaStore.MediaColumns.IS_PENDING, 1);
                existing = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (existing == null) throw new IOException(Lang.get(context, R.string.err_create_download_file));
                store.setPendingUri(jobId, key, existing.toString());
            }
            this.uri = existing;
            this.size = existingSize;
        }

        private long sizeOf(Uri target) {
            try (ParcelFileDescriptor descriptor = resolver.openFileDescriptor(target, "r")) {
                return descriptor == null ? -1 : descriptor.getStatSize();
            } catch (Exception e) {
                return -1;
            }
        }

        @Override
        long existingBytes() {
            return size;
        }

        @Override
        OutputStream open(boolean append) throws IOException {
            OutputStream out = resolver.openOutputStream(uri, append ? "wa" : "wt");
            if (out == null) throw new IOException(Lang.get(context, R.string.err_no_download_access));
            return out;
        }

        @Override
        void finish() {
            ContentValues values = new ContentValues();
            values.put(MediaStore.MediaColumns.IS_PENDING, 0);
            resolver.update(uri, values, null, null);
            store.setPendingUri(jobId, key, null);
        }

        @Override
        String location() {
            return relativePath + "/" + fileName;
        }
    }
}
