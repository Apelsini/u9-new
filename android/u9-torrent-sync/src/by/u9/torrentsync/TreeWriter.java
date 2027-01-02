package by.u9.torrentsync;

import android.content.ContentResolver;
import android.database.Cursor;
import android.net.Uri;
import android.provider.DocumentsContract;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

/** Copies finished files into a folder the user picked with the system folder chooser (Storage Access Framework). */
final class TreeWriter {
    private TreeWriter() {
    }

    /** Human readable name of a picked folder, for example {@code Память устройства/Movies/Torrents}. */
    static String describe(Uri tree) {
        String id;
        try {
            id = DocumentsContract.getTreeDocumentId(tree);
        } catch (IllegalArgumentException e) {
            return tree.toString();
        }
        int colon = id.indexOf(':');
        String volume = colon >= 0 ? id.substring(0, colon) : id;
        String path = colon >= 0 ? id.substring(colon + 1) : "";
        String root = "primary".equals(volume) ? "Память устройства" : "Накопитель " + volume;
        return path.isEmpty() ? root : root + "/" + path;
    }

    /** True when the app may create files and folders directly inside the picked folder. */
    static boolean canCreate(ContentResolver resolver, Uri tree) {
        Uri root = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree));
        try (Cursor cursor = resolver.query(root, new String[]{DocumentsContract.Document.COLUMN_FLAGS}, null, null, null)) {
            if (cursor == null || !cursor.moveToFirst()) return false;
            return (cursor.getInt(0) & DocumentsContract.Document.FLAG_DIR_SUPPORTS_CREATE) != 0;
        } catch (RuntimeException e) {
            return false;
        }
    }

    /**
     * Copies {@code source} to {@code <tree>/<relativeDirectory>/<fileName>}, creating folders as needed.
     * A file with the same name (left by an interrupted earlier attempt) is replaced.
     */
    static void copyInto(ContentResolver resolver, Uri tree, String relativeDirectory, String fileName,
                         String mimeType, File source) throws IOException {
        String parentId = DocumentsContract.getTreeDocumentId(tree);
        for (String segment : relativeDirectory.split("/")) {
            if (segment.isEmpty()) continue;
            parentId = childDirectory(resolver, tree, parentId, segment);
        }
        Uri parent = DocumentsContract.buildDocumentUriUsingTree(tree, parentId);
        String existing = findChild(resolver, tree, parentId, fileName);
        if (existing != null) {
            try {
                DocumentsContract.deleteDocument(resolver, DocumentsContract.buildDocumentUriUsingTree(tree, existing));
            } catch (Exception e) {
                throw new IOException("Не удалось заменить существующий файл " + fileName);
            }
        }
        Uri target;
        try {
            target = DocumentsContract.createDocument(resolver, parent, mimeType, fileName);
        } catch (Exception e) {
            throw new IOException("Не удалось создать файл в выбранной папке: " + e.getMessage());
        }
        if (target == null) throw new IOException("Не удалось создать файл в выбранной папке");
        try (InputStream in = new FileInputStream(source);
             OutputStream out = resolver.openOutputStream(target, "w")) {
            if (out == null) throw new IOException("Нет доступа к выбранной папке");
            byte[] buffer = new byte[256 * 1024];
            int read;
            while ((read = in.read(buffer)) != -1) out.write(buffer, 0, read);
        } catch (IOException e) {
            try {
                DocumentsContract.deleteDocument(resolver, target);
            } catch (Exception ignored) {
                // Best effort: the half-written file is replaced on the next attempt.
            }
            throw e;
        }
    }

    private static String childDirectory(ContentResolver resolver, Uri tree, String parentId, String name)
            throws IOException {
        String existing = findChild(resolver, tree, parentId, name);
        if (existing != null) return existing;
        Uri parent = DocumentsContract.buildDocumentUriUsingTree(tree, parentId);
        Uri created;
        try {
            created = DocumentsContract.createDocument(resolver, parent, DocumentsContract.Document.MIME_TYPE_DIR, name);
        } catch (Exception e) {
            throw new IOException("Не удалось создать папку «" + name + "»: " + e.getMessage());
        }
        if (created == null) throw new IOException("Не удалось создать папку «" + name + "»");
        return DocumentsContract.getDocumentId(created);
    }

    private static String findChild(ContentResolver resolver, Uri tree, String parentId, String name) {
        Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, parentId);
        String[] columns = {DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME};
        try (Cursor cursor = resolver.query(children, columns, null, null, null)) {
            if (cursor == null) return null;
            while (cursor.moveToNext()) {
                if (name.equals(cursor.getString(1))) return cursor.getString(0);
            }
        } catch (RuntimeException e) {
            return null;
        }
        return null;
    }
}
