package by.u9.torrentsync;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.provider.DocumentsContract;

import java.io.IOException;

/** Finds or creates files inside a folder the user picked with the system folder chooser (Storage Access Framework). */
final class TreeWriter {
    private TreeWriter() {
    }

    /** A document inside the picked folder and how many bytes it already holds. */
    static final class Entry {
        final Uri uri;
        final long size;

        Entry(Uri uri, long size) {
            this.uri = uri;
            this.size = size;
        }
    }

    /** Human readable name of a picked folder, for example {@code Device storage/Movies/Torrents}. */
    static String describe(Context context, Uri tree) {
        String id;
        try {
            id = DocumentsContract.getTreeDocumentId(tree);
        } catch (IllegalArgumentException e) {
            return tree.toString();
        }
        int colon = id.indexOf(':');
        String volume = colon >= 0 ? id.substring(0, colon) : id;
        String path = colon >= 0 ? id.substring(colon + 1) : "";
        return PathTarget.withRoot(context, volume, path);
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
     * Returns {@code <tree>/<relativeDirectory>/<fileName>}, creating folders and the (empty) file as needed.
     * An existing file is returned as it is, so an interrupted download can continue in it.
     */
    static Entry locate(Context context, Uri tree, String relativeDirectory, String fileName, String mimeType)
            throws IOException {
        ContentResolver resolver = context.getContentResolver();
        String parentId = DocumentsContract.getTreeDocumentId(tree);
        for (String segment : relativeDirectory.split("/")) {
            if (segment.isEmpty()) continue;
            parentId = childDirectory(context, tree, parentId, segment);
        }
        Child existing = findChild(resolver, tree, parentId, fileName);
        if (existing != null) {
            return new Entry(DocumentsContract.buildDocumentUriUsingTree(tree, existing.id), existing.size);
        }
        Uri parent = DocumentsContract.buildDocumentUriUsingTree(tree, parentId);
        Uri created;
        try {
            created = DocumentsContract.createDocument(resolver, parent, mimeType, fileName);
        } catch (Exception e) {
            throw new IOException(Lang.get(context, R.string.err_create_tree_file, String.valueOf(e.getMessage())));
        }
        if (created == null) throw new IOException(Lang.get(context, R.string.err_create_tree_file, "null"));
        return new Entry(created, 0);
    }

    private static String childDirectory(Context context, Uri tree, String parentId, String name) throws IOException {
        ContentResolver resolver = context.getContentResolver();
        Child existing = findChild(resolver, tree, parentId, name);
        if (existing != null) return existing.id;
        Uri parent = DocumentsContract.buildDocumentUriUsingTree(tree, parentId);
        Uri created;
        try {
            created = DocumentsContract.createDocument(resolver, parent, DocumentsContract.Document.MIME_TYPE_DIR, name);
        } catch (Exception e) {
            throw new IOException(Lang.get(context, R.string.err_create_tree_dir, name, String.valueOf(e.getMessage())));
        }
        if (created == null) throw new IOException(Lang.get(context, R.string.err_create_tree_dir, name, "null"));
        return DocumentsContract.getDocumentId(created);
    }

    private static final class Child {
        final String id;
        final long size;

        Child(String id, long size) {
            this.id = id;
            this.size = size;
        }
    }

    private static Child findChild(ContentResolver resolver, Uri tree, String parentId, String name) {
        Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, parentId);
        String[] columns = {DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                DocumentsContract.Document.COLUMN_SIZE};
        try (Cursor cursor = resolver.query(children, columns, null, null, null)) {
            if (cursor == null) return null;
            while (cursor.moveToNext()) {
                if (name.equals(cursor.getString(1))) {
                    return new Child(cursor.getString(0), cursor.isNull(2) ? 0 : cursor.getLong(2));
                }
            }
        } catch (RuntimeException e) {
            return null;
        }
        return null;
    }
}
