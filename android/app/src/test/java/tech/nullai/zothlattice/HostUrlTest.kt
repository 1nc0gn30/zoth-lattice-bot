package tech.nullai.zothlattice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class HostUrlTest {
    @Test
    fun bareHostUsesHttp8000() {
        assertEquals("http://100.64.0.2:8000", HostUrl.parse("100.64.0.2")!!.origin())
        assertEquals("http://192.168.1.20:8000", HostUrl.parse("  192.168.1.20  ")!!.origin())
    }

    @Test
    fun bare8444UsesHttps() {
        assertEquals("https://100.64.0.2:8444", HostUrl.parse("100.64.0.2:8444")!!.origin())
        assertEquals("https://10.0.0.4:8444", HostUrl.parse("10.0.0.4:8444/deck")!!.origin())
    }

    @Test
    fun explicitUrlKeepsSchemeHostAndPort() {
        assertEquals(
            "http://10.0.0.8:9000",
            HostUrl.parse("http://10.0.0.8:9000/anything?x=1")!!.origin(),
        )
        assertEquals(
            "https://lattice.tail.ts.net:8444",
            HostUrl.parse("https://lattice.tail.ts.net")!!.origin(),
        )
        assertEquals(
            "http://ab.tail.ts.net:8000",
            HostUrl.parse("HTTP://AB.TAIL.TS.NET:8000/")!!.origin(),
        )
    }

    @Test
    fun retargetKeepsTheHost() {
        assertEquals(
            "https://10.1.2.3:8444",
            HostUrl.retarget("http://10.1.2.3:8000", "https", 8444),
        )
        assertEquals(
            "http://my-pc.tail.ts.net:8000",
            HostUrl.retarget("my-pc.tail.ts.net", "http", 8000),
        )
        assertNull(HostUrl.retarget("   ", "https", 8444))
    }

    @Test
    fun rejectsCredentialsAndNonHttpSchemes() {
        assertNull(HostUrl.parse("http://user:pass@10.0.0.1:8000"))
        assertNull(HostUrl.parse("javascript:alert(1)"))
        assertNull(HostUrl.parse("file:///android_asset/web_ui.html"))
        assertNull(HostUrl.parse("ftp://10.0.0.1"))
        assertNull(HostUrl.parse(""))
        assertNull(HostUrl.parse("   "))
        assertNull(HostUrl.parse("http://"))
    }

    @Test
    fun sameHostIgnoresPortAndRejectsLookalikes() {
        val endpoint = HostUrl.parse("http://10.0.0.5:8000")!!
        assertTrue(HostUrl.sameHost(endpoint, "https://10.0.0.5:8444/api/companion"))
        assertFalse(HostUrl.sameHost(endpoint, "https://10.0.0.6:8444/"))
        assertFalse(HostUrl.sameHost(endpoint, "https://10.0.0.5.evil.com/"))
        assertFalse(HostUrl.sameHost(endpoint, "https://evil.com/?next=https://10.0.0.5:8444"))
        assertFalse(HostUrl.sameHost(endpoint, null))
    }

    @Test
    fun ipv6RoundTrips() {
        val endpoint = HostUrl.parse("https://[fd7a:115c:a1e0::32]:8444")
        assertNotNull(endpoint)
        assertEquals("https", endpoint!!.scheme)
        assertEquals(8444, endpoint.port)
        assertTrue(endpoint.host.contains("fd7a"))
        val again = HostUrl.parse(endpoint.origin())
        assertEquals(endpoint.host, again!!.host)
        assertEquals(endpoint.port, again.port)
        assertEquals(endpoint.scheme, again.scheme)
    }

    @Test
    fun originRoundTrips() {
        val first = HostUrl.parse("https://100.88.1.9:8444/")!!
        val second = HostUrl.parse(first.origin())!!
        assertEquals(first, second)
    }

    @Test
    fun downloadNamesPreferContentDisposition() {
        assertEquals(
            "zoth_live_clip.wav",
            DownloadNames.choose("attachment; filename=\"zoth_live_clip.wav\"", "https://10.0.0.1:8444/api/audio/clip.wav?sec=30"),
        )
        assertEquals(
            "clip.wav",
            DownloadNames.choose(null, "http://10.0.0.1:8000/api/audio/clip.wav?sec=30"),
        )
        assertEquals("audio/wav", DownloadNames.mimeFor("clip.wav", null))
        assertEquals("audio/wav", DownloadNames.mimeFor("clip.wav", "application/octet-stream"))
    }

    @Test
    fun deckApiCallsStayRootRelative() {
        val html = repoWebUi().readText()
        val fetches = Regex("""fetch\(\s*['"]([^'"]*)['"]""")
            .findAll(html)
            .map { it.groupValues[1] }
            .toList()
        assertTrue("expected root-relative fetch() calls", fetches.isNotEmpty())
        val badFetches = fetches.filter { !it.startsWith("/") }
        assertEquals(emptyList<String>(), badFetches)

        val templates = Regex("""fetch\(\s*`([^`$]+)""")
            .findAll(html)
            .map { it.groupValues[1] }
            .toList()
        assertEquals(emptyList<String>(), templates.filter { !it.startsWith("/") })

        val attrs = Regex("""(?:src|href)\s*=\s*['"]([^'"]+)['"]""")
            .findAll(html)
            .map { it.groupValues[1] }
            .toList()
        val badAttrs = attrs.filter { !isBundledSafeUrl(it) }
        assertEquals(emptyList<String>(), badAttrs)
        assertTrue(html.contains("async function api(path,body)"))
        assertTrue(html.contains("const r=await fetch(path,opts)"))
    }

    private fun isBundledSafeUrl(value: String): Boolean {
        return value.isEmpty() ||
            value.startsWith("#") ||
            value.startsWith("/") ||
            value.startsWith("http://") ||
            value.startsWith("https://") ||
            value.startsWith("data:") ||
            value.startsWith("\${")
    }

    private fun repoWebUi(): File {
        var dir = File(System.getProperty("user.dir") ?: error("user.dir is unset")).absoluteFile
        repeat(8) {
            val candidate = File(dir, "host/web_ui.html")
            if (candidate.isFile) return candidate
            dir = dir.parentFile ?: error("host/web_ui.html not found")
        }
        error("host/web_ui.html not found from ${System.getProperty("user.dir")}")
    }
}
