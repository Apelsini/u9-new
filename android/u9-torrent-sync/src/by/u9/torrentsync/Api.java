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
        /** Server, content type and the start of the response body, for the activity log. */
        final String detail;

        HttpError(int code) {
            this(code, "");
        }

        HttpError(int code, String detail) {
            super("HTTP " + code);
            this.code = code;
            this.detail = detail;
        }

        /** True for answers that usually clear up by themselves (an overloaded or restarting server). */
        boolean isTransient() {
            return code == 408 || code == 413 || code == 429 || code >= 500;
        }
    }

    /** Builds an error for a non-success answer, capturing what the server (or a proxy in front of it) said. */
    static HttpError failure(HttpURLConnection connection, int code) {
        StringBuilder detail = new StringBuilder();
        for (String header : new String[]{"Server", "Content-Type", "Content-Length", "Retry-After", "Via"}) {
            String value = connection.getHeaderField(header);
            if (value != null) detail.append(header).append(": ").append(value).append("; ");
        }
        InputStream body = connection.getErrorStream();
        if (body != null) {
            try (InputStream in = body) {
                byte[] buffer = new byte[400];
                int read = in.read(buffer);
                if (read > 0) {
                    String text = new String(buffer, 0, read, StandardCharsets.UTF_8)
                            .replaceAll("<[^>]*>", " ").replaceAll("\\s+", " ").trim();
                    if (!text.isEmpty()) detail.append("ответ: ").append(text);
                }
            } catch (IOException ignored) {
                // The status code alone is still useful.
            }
        }
        return new HttpError(code, detail.toString().trim());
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
            if (code != HttpURLConnection.HTTP_OK) throw failure(connection, code);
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
        return open(pathOrUrl, rangeStart, -1);
    }

    /** Like {@link #open(String, long)}, but a non-negative {@code rangeEnd} (inclusive) caps the answer to one chunk. */
    HttpURLConnection open(String pathOrUrl, long rangeStart, long rangeEnd) throws IOException {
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
        connection.setRequestProperty("Accept-Encoding", "identity");
        connection.setRequestProperty("User-Agent", "u9-torrent-sync/" + BuildInfo.VERSION_NAME);
        if (rangeStart > 0 || rangeEnd >= 0) {
            connection.setRequestProperty("Range",
                    "bytes=" + rangeStart + "-" + (rangeEnd >= 0 ? String.valueOf(rangeEnd) : ""));
        }
        return connection;
    }
}
