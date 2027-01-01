package by.u9.torrentsync;

import android.util.Base64;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** Minimal client for the u9.by torrent device API (HTTP Basic auth over HTTPS). */
final class Api {
    static final String PING = "/tools/torrent/device/ping/";
    static final String JOBS = "/tools/torrent/device/jobs/";

    static final class HttpError extends IOException {
        final int code;

        HttpError(int code) {
            super("HTTP " + code);
            this.code = code;
        }
    }

    private final String base;
    private final String authorization;

    Api(String server, String username, String password) {
        String trimmed = server.trim();
        while (trimmed.endsWith("/")) trimmed = trimmed.substring(0, trimmed.length() - 1);
        base = trimmed;
        byte[] token = (username + ":" + password).getBytes(StandardCharsets.UTF_8);
        authorization = "Basic " + Base64.encodeToString(token, Base64.NO_WRAP);
    }

    JSONObject getJson(String pathOrUrl) throws IOException, JSONException {
        HttpURLConnection connection = open(pathOrUrl, 0);
        try {
            int code = connection.getResponseCode();
            if (code != HttpURLConnection.HTTP_OK) throw new HttpError(code);
            try (InputStream in = connection.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                int read;
                while ((read = in.read(buffer)) != -1) {
                    out.write(buffer, 0, read);
                    if (out.size() > 8 * 1024 * 1024) throw new IOException("Response too large");
                }
                return new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
            }
        } finally {
            connection.disconnect();
        }
    }

    /** Opens a GET request; a positive {@code rangeStart} asks the server to resume from that byte. */
    HttpURLConnection open(String pathOrUrl, long rangeStart) throws IOException {
        URL url = new URL(pathOrUrl.startsWith("/") ? base + pathOrUrl : pathOrUrl);
        if (!"https".equals(url.getProtocol()) || !url.getHost().equalsIgnoreCase(new URL(base).getHost())) {
            throw new IOException("Refusing to send credentials to " + url.getHost());
        }
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(20_000);
        connection.setReadTimeout(60_000);
        connection.setRequestProperty("Authorization", authorization);
        connection.setRequestProperty("Accept", "application/json, */*");
        connection.setRequestProperty("User-Agent", "u9-torrent-sync/" + BuildInfo.VERSION_NAME);
        if (rangeStart > 0) connection.setRequestProperty("Range", "bytes=" + rangeStart + "-");
        return connection;
    }
}
