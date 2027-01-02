package by.u9.torrentsync;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.HashSet;
import java.util.Set;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Settings, credentials (password encrypted with an Android Keystore key), sync status and per-torrent progress. */
final class Store {
    static final String PREFS = "u9sync";
    static final String KEY_STATUS = "status";
    static final String KEY_PROGRESS = "progress";
    static final String DEFAULT_SERVER = "https://u9.by";

    private static final String KEY_ALIAS = "u9sync-password";
    private static final String KEY_SERVER = "server";
    private static final String KEY_USERNAME = "username";
    private static final String KEY_PASSWORD = "password_enc";
    private static final String KEY_UNMETERED = "unmetered_only";
    private static final String KEY_TARGET_TREE = "target_tree";
    private static final String KEY_TARGET_PATH = "target_path";
    private static final String DONE_PREFIX = "done_";

    private final SharedPreferences prefs;

    Store(Context context) {
        prefs = context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    SharedPreferences prefs() {
        return prefs;
    }

    String server() {
        return prefs.getString(KEY_SERVER, DEFAULT_SERVER);
    }

    String username() {
        return prefs.getString(KEY_USERNAME, "");
    }

    boolean unmeteredOnly() {
        return prefs.getBoolean(KEY_UNMETERED, true);
    }

    void setUnmeteredOnly(boolean value) {
        prefs.edit().putBoolean(KEY_UNMETERED, value).apply();
    }

    /** Folder picked with the system chooser, or null to use Download/u9-torrents. */
    String targetTree() {
        return prefs.getString(KEY_TARGET_TREE, null);
    }

    void setTargetTree(String uri) {
        SharedPreferences.Editor editor = prefs.edit();
        if (uri == null) editor.remove(KEY_TARGET_TREE);
        else editor.putString(KEY_TARGET_TREE, uri).remove(KEY_TARGET_PATH);
        editor.apply();
    }

    /** Folder picked without the system folder chooser, as {@code <volume>:<path>} (for example {@code primary:Movies/Torrents}). */
    String targetPath() {
        return prefs.getString(KEY_TARGET_PATH, null);
    }

    void setTargetPath(String path) {
        SharedPreferences.Editor editor = prefs.edit();
        if (path == null) editor.remove(KEY_TARGET_PATH);
        else editor.putString(KEY_TARGET_PATH, path).remove(KEY_TARGET_TREE);
        editor.apply();
    }

    boolean hasCredentials() {
        return !username().isEmpty() && prefs.contains(KEY_PASSWORD);
    }

    String password() {
        String stored = prefs.getString(KEY_PASSWORD, null);
        if (stored == null) return null;
        try {
            String[] parts = stored.split(":", 2);
            byte[] iv = Base64.decode(parts[0], Base64.NO_WRAP);
            byte[] data = Base64.decode(parts[1], Base64.NO_WRAP);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key(), new GCMParameterSpec(128, iv));
            return new String(cipher.doFinal(data), StandardCharsets.UTF_8);
        } catch (Exception e) {
            return null;
        }
    }

    void saveCredentials(String server, String username, String password, boolean unmeteredOnly) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key());
        byte[] data = cipher.doFinal(password.getBytes(StandardCharsets.UTF_8));
        String encoded = Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP) + ":"
                + Base64.encodeToString(data, Base64.NO_WRAP);
        prefs.edit()
                .putString(KEY_SERVER, server)
                .putString(KEY_USERNAME, username)
                .putString(KEY_PASSWORD, encoded)
                .putBoolean(KEY_UNMETERED, unmeteredOnly)
                .apply();
    }

    void signOut() {
        prefs.edit().remove(KEY_PASSWORD).remove(KEY_STATUS).remove(KEY_PROGRESS).apply();
    }

    void setStatus(String text, int progressPermille) {
        prefs.edit().putString(KEY_STATUS, text).putInt(KEY_PROGRESS, progressPermille).apply();
    }

    String status() {
        return prefs.getString(KEY_STATUS, "");
    }

    int progress() {
        return prefs.getInt(KEY_PROGRESS, -1);
    }

    Set<String> doneFiles(long jobId) {
        return new HashSet<>(prefs.getStringSet(DONE_PREFIX + jobId, new HashSet<String>()));
    }

    void markFileDone(long jobId, String path) {
        Set<String> done = doneFiles(jobId);
        done.add(path);
        prefs.edit().putStringSet(DONE_PREFIX + jobId, done).commit();
    }

    void clearJob(long jobId) {
        prefs.edit().remove(DONE_PREFIX + jobId).commit();
    }

    private static SecretKey key() throws Exception {
        KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
        keyStore.load(null);
        if (keyStore.containsAlias(KEY_ALIAS)) {
            return ((KeyStore.SecretKeyEntry) keyStore.getEntry(KEY_ALIAS, null)).getSecretKey();
        }
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(
                KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build());
        return generator.generateKey();
    }
}
