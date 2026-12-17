package tech.nullai.zothlattice

import android.annotation.SuppressLint
import android.content.ContentValues
import android.content.Context
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.IOException
import java.net.URI
import java.net.URLDecoder
import java.security.SecureRandom
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLException
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

sealed class Probe {
    data object Up : Probe()
    data object Unreachable : Probe()
    data class Tls(val detail: String) : Probe()
}

/**
 * Short HTTP calls to the companion (reachability and file downloads).
 *
 * The deck itself is loaded by WebView so multipart screen mirrors and the
 * chunked PCM listen-in stay on Chromium's network stack. This client is only
 * for requests that have a definite end.
 *
 * When [trustSelfSigned] is set, certificate checks are skipped solely for the
 * saved host. The companion mints a new self-signed cert every time it starts,
 * so pinning a leaf would lock the phone out after each restart. The hostname
 * still has to be the one the user saved, and redirects are not followed.
 */
class CompanionClient {
    fun probe(endpoint: CompanionEndpoint, trustSelfSigned: Boolean): Probe {
        val request = Request.Builder()
            .url(endpoint.origin() + "/health")
            .header("Accept", "application/json")
            .get()
            .build()
        return try {
            httpClient(endpoint.host, trustSelfSigned, readSeconds = 10)
                .newCall(request)
                .execute()
                .use { Probe.Up }
        } catch (e: SSLException) {
            Probe.Tls(e.message ?: "certificate rejected")
        } catch (_: IOException) {
            Probe.Unreachable
        } catch (_: IllegalArgumentException) {
            Probe.Unreachable
        }
    }

    fun saveToDownloads(
        context: Context,
        url: String,
        saved: SavedHost,
        contentDisposition: String?,
        mimeType: String?,
    ): String {
        val uri = try {
            URI(url)
        } catch (e: Exception) {
            throw IOException("Bad download URL")
        }
        val scheme = uri.scheme?.lowercase()
        if (scheme != "http" && scheme != "https") throw IOException("Unsupported download")
        val host = uri.host ?: throw IOException("Download is missing a host")
        if (!host.equals(saved.endpoint.host, ignoreCase = true)) {
            throw IOException("Refusing a download from a different host")
        }
        val name = DownloadNames.choose(contentDisposition, url)
        val mime = DownloadNames.mimeFor(name, mimeType)
        val request = Request.Builder().url(url).get().build()
        httpClient(saved.endpoint.host, saved.trustSelfSigned, readSeconds = 60)
            .newCall(request)
            .execute()
            .use { response ->
                if (!response.isSuccessful) throw IOException("HTTP ${response.code}")
                val body = response.body ?: throw IOException("Empty download")
                writeDownload(context, name, mime, body.byteStream())
            }
        return name
    }

    private fun writeDownload(context: Context, name: String, mime: String, input: java.io.InputStream) {
        if (Build.VERSION.SDK_INT >= 29) {
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, name)
                put(MediaStore.MediaColumns.MIME_TYPE, mime)
                put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val collection = MediaStore.Downloads.EXTERNAL_CONTENT_URI
            val item = context.contentResolver.insert(collection, values)
                ?: throw IOException("Could not create a Downloads entry")
            try {
                context.contentResolver.openOutputStream(item)?.use { output ->
                    copyCapped(input, output)
                } ?: throw IOException("Could not write the download")
                values.clear()
                values.put(MediaStore.MediaColumns.IS_PENDING, 0)
                context.contentResolver.update(item, values, null, null)
            } catch (e: Exception) {
                context.contentResolver.delete(item, null, null)
                if (e is IOException) throw e
                throw IOException(e.message ?: "Download failed", e)
            }
        } else {
            val dir = context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
                ?: throw IOException("No download folder")
            val dest = java.io.File(dir, name)
            dest.outputStream().use { output -> copyCapped(input, output) }
        }
    }

    private fun copyCapped(input: java.io.InputStream, output: java.io.OutputStream) {
        val buffer = ByteArray(8192)
        var total = 0L
        while (true) {
            val n = input.read(buffer)
            if (n < 0) break
            total += n
            if (total > MAX_BYTES) throw IOException("File is larger than 32 MB")
            output.write(buffer, 0, n)
        }
    }

    private fun httpClient(host: String, trustSelfSigned: Boolean, readSeconds: Long): OkHttpClient {
        val builder = OkHttpClient.Builder()
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(readSeconds, TimeUnit.SECONDS)
            .writeTimeout(20, TimeUnit.SECONDS)
            .followRedirects(false)
            .followSslRedirects(false)
        if (trustSelfSigned) {
            val trust = SavedHostTrust()
            val context = SSLContext.getInstance("TLS")
            context.init(null, arrayOf<TrustManager>(trust), SecureRandom())
            builder.sslSocketFactory(context.socketFactory, trust)
            builder.hostnameVerifier { hostname, _ -> hostname.equals(host, ignoreCase = true) }
        }
        return builder.build()
    }

    private companion object {
        const val MAX_BYTES = 32L * 1024L * 1024L
    }
}

/**
 * Accepts the companion's rotating self-signed certificate. Callers must still
 * pin the connection to the saved host via the hostname verifier.
 */
@SuppressLint("CustomX509TrustManager", "TrustAllX509TrustManager")
private class SavedHostTrust : X509TrustManager {
    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

internal object DownloadNames {
    fun choose(disposition: String?, url: String): String {
        val fromHeader = disposition?.let { headerName(it) }
        if (!fromHeader.isNullOrBlank()) return sanitize(fromHeader)
        val path = try {
            URI(url).path
        } catch (_: Exception) {
            null
        }
        val last = path?.substringAfterLast('/').orEmpty()
        return sanitize(if (last.isNotBlank()) last else "zoth_download.bin")
    }

    fun mimeFor(name: String, reported: String?): String {
        val clean = reported?.substringBefore(';')?.trim().orEmpty()
        if (clean.isNotEmpty() && !clean.equals("application/octet-stream", ignoreCase = true)) return clean
        return when {
            name.endsWith(".wav", ignoreCase = true) -> "audio/wav"
            name.endsWith(".png", ignoreCase = true) -> "image/png"
            name.endsWith(".svg", ignoreCase = true) -> "image/svg+xml"
            name.endsWith(".json", ignoreCase = true) -> "application/json"
            else -> if (clean.isNotEmpty()) clean else "application/octet-stream"
        }
    }

    private fun headerName(disposition: String): String? {
        val star = Regex("""filename\*\s*=\s*[^']*''([^;]+)""", RegexOption.IGNORE_CASE).find(disposition)
        val quoted = Regex("""filename\s*=\s*"([^"]+)"""", RegexOption.IGNORE_CASE).find(disposition)
        val plain = Regex("""filename\s*=\s*([^;]+)""", RegexOption.IGNORE_CASE).find(disposition)
        val raw = (star ?: quoted ?: plain)?.groupValues?.get(1)?.trim()?.trim('"') ?: return null
        return try {
            URLDecoder.decode(raw, "UTF-8")
        } catch (_: Exception) {
            raw
        }
    }

    fun sanitize(raw: String): String {
        val base = raw.substringAfterLast('/').substringAfterLast('\\').trim()
        val cleaned = base.replace(Regex("""[^A-Za-z0-9._-]"""), "_").trim(' ', '.', '_')
        if (cleaned.isEmpty()) return "zoth_download.bin"
        return cleaned.take(80)
    }
}
