package tech.nullai.zothlattice

import android.content.Context

data class SavedHost(
    val endpoint: CompanionEndpoint,
    val trustSelfSigned: Boolean,
)

class HostStore(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun load(): SavedHost? {
        val raw = prefs.getString(KEY_ORIGIN, null) ?: return null
        val endpoint = HostUrl.parse(raw) ?: return null
        val trust = prefs.getBoolean(KEY_TRUST, endpoint.scheme == "https")
        return SavedHost(endpoint, trust)
    }

    fun save(saved: SavedHost) {
        prefs.edit()
            .putString(KEY_ORIGIN, saved.endpoint.origin())
            .putBoolean(KEY_TRUST, saved.trustSelfSigned)
            .apply()
    }

    private companion object {
        const val PREFS = "zoth_lattice_host"
        const val KEY_ORIGIN = "origin"
        const val KEY_TRUST = "trust_self_signed"
    }
}
