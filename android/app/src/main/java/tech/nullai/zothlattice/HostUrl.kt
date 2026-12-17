package tech.nullai.zothlattice

import java.net.URI

/**
 * LAN or Tailscale address of the Python companion.
 *
 * A bare host becomes `http://host:8000`. A bare host that already ends in
 * `:8444` becomes `https://host:8444`. An `https` URL with no port uses 8444,
 * because that is the companion's phone-mic listener, not 443.
 */
data class CompanionEndpoint(
    val scheme: String,
    val host: String,
    val port: Int,
) {
    fun origin(): String {
        val bracketed = if (':' in host && !host.startsWith("[")) "[$host]" else host
        return "$scheme://$bracketed:$port"
    }
}

object HostUrl {
    private val schemePrefix = Regex("^[a-zA-Z][a-zA-Z0-9+.-]*://")

    fun parse(raw: String): CompanionEndpoint? {
        val trimmed = raw.trim().trim('\uFEFF')
        if (trimmed.isEmpty() || trimmed.any { it.isISOControl() || it.isWhitespace() }) return null
        val withScheme = when {
            schemePrefix.containsMatchIn(trimmed) -> trimmed
            trimmed.substringBefore('/').endsWith(":8444") -> "https://$trimmed"
            else -> "http://$trimmed"
        }
        val uri = try {
            URI(withScheme)
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https") return null
        if (!uri.rawUserInfo.isNullOrEmpty()) return null
        val host = uri.host?.trim()?.lowercase().orEmpty()
        if (host.isEmpty()) return null
        val port = when (val explicit = uri.port) {
            -1 -> if (scheme == "https") 8444 else 8000
            in 1..65535 -> explicit
            else -> return null
        }
        return CompanionEndpoint(scheme, host, port)
    }

    fun retarget(raw: String, scheme: String, port: Int): String? {
        if (scheme != "http" && scheme != "https") return null
        if (port !in 1..65535) return null
        val endpoint = parse(raw) ?: return null
        return CompanionEndpoint(scheme, endpoint.host, port).origin()
    }

    /** Host match only. Port 8000 and 8444 on the same machine are one companion. */
    fun sameHost(endpoint: CompanionEndpoint, url: String?): Boolean {
        if (url.isNullOrBlank()) return false
        val host = try {
            URI(url).host
        } catch (_: Exception) {
            return false
        } ?: return false
        return host.equals(endpoint.host, ignoreCase = true)
    }
}
