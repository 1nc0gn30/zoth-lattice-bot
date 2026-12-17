package tech.nullai.zothlattice

import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.net.http.SslError
import android.os.Bundle
import android.util.Log
import android.view.View
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.webkit.ConsoleMessage
import android.webkit.PermissionRequest
import android.webkit.SslErrorHandler
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import tech.nullai.zothlattice.databinding.ActivityMainBinding
import java.util.concurrent.Executors

/**
 * Phone shell for the lattice deck.
 *
 * `host/web_ui.html` is copied into assets at build time and loaded with the
 * saved companion URL as its document origin. Root-relative `/api/...` calls,
 * images, and audio then hit that host the same way they do in a browser tab.
 * The HTML file itself is not rewritten.
 */
class MainActivity : AppCompatActivity() {
    private lateinit var binding: ActivityMainBinding
    private val store by lazy { HostStore(this) }
    private val client = CompanionClient()
    private val io = Executors.newSingleThreadExecutor()
    private var loadGeneration = 0
    private var pendingMic: PermissionRequest? = null
    private var lastDownloadUrl = ""
    private var lastDownloadAt = 0L

    private val micPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        val request = pendingMic
        pendingMic = null
        if (request == null) return@registerForActivityResult
        if (granted) {
            request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
        } else {
            request.deny()
            toast(R.string.mic_denied)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        WindowInsetsControllerCompat(window, binding.root).isAppearanceLightStatusBars = false
        ViewCompat.setOnApplyWindowInsetsListener(binding.root) { _, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            binding.hostBar.setPadding(
                binding.hostBar.paddingLeft,
                bars.top + dp(8),
                binding.hostBar.paddingRight,
                dp(8),
            )
            binding.content.setPadding(0, 0, 0, maxOf(bars.bottom, ime.bottom))
            insets
        }
        configureDeck()
        binding.hostButton.setOnClickListener {
            if (binding.setupPanel.visibility == View.VISIBLE && store.load() != null) hideSetup()
            else showSetup()
        }
        binding.banner.setOnClickListener { showSetup() }
        binding.httpButton.setOnClickListener { applyPreset("http", 8000) }
        binding.httpsButton.setOnClickListener { applyPreset("https", 8444) }
        binding.saveButton.setOnClickListener { saveHost() }
        binding.hostInput.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                saveHost()
                true
            } else {
                false
            }
        }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    binding.setupPanel.visibility == View.VISIBLE && store.load() != null -> hideSetup()
                    binding.deck.canGoBack() -> binding.deck.goBack()
                    else -> finish()
                }
            }
        })
        val saved = store.load()
        if (saved == null) showSetup() else loadDeck(saved)
    }

    override fun onResume() {
        super.onResume()
        if (::binding.isInitialized) binding.deck.onResume()
    }

    override fun onPause() {
        if (::binding.isInitialized) binding.deck.onPause()
        super.onPause()
    }

    override fun onDestroy() {
        io.shutdownNow()
        if (::binding.isInitialized) {
            binding.deck.apply {
                stopLoading()
                webChromeClient = null
                (parent as? android.view.ViewGroup)?.removeView(this)
                destroy()
            }
        }
        super.onDestroy()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureDeck() {
        val deck = binding.deck
        deck.setBackgroundColor(Color.parseColor("#08090D"))
        with(deck.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            useWideViewPort = true
            loadWithOverviewMode = true
            builtInZoomControls = false
            displayZoomControls = false
            allowFileAccess = false
            allowContentAccess = false
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            userAgentString = (userAgentString ?: "") + " ZothLattice/1.0"
            if (android.os.Build.VERSION.SDK_INT >= 33) {
                isAlgorithmicDarkeningAllowed = false
            }
        }
        deck.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) {
                val wantsAudio = request.resources.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)
                if (!wantsAudio) {
                    request.deny()
                    return
                }
                if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) ==
                    android.content.pm.PackageManager.PERMISSION_GRANTED
                ) {
                    request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                    return
                }
                pendingMic?.deny()
                pendingMic = request
                micPermission.launch(android.Manifest.permission.RECORD_AUDIO)
            }

            override fun onProgressChanged(view: WebView?, newProgress: Int) {
                binding.progress.visibility = if (newProgress in 1..99) View.VISIBLE else View.GONE
                binding.progress.progress = newProgress
            }

            override fun onConsoleMessage(consoleMessage: ConsoleMessage?): Boolean {
                if (consoleMessage != null) {
                    Log.d(
                        TAG,
                        "${consoleMessage.messageLevel()} ${consoleMessage.message()} " +
                            "(${consoleMessage.sourceId()}:${consoleMessage.lineNumber()})",
                    )
                }
                return true
            }
        }
        deck.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val uri = request.url ?: return true
                val scheme = uri.scheme?.lowercase()
                if (scheme != "http" && scheme != "https") return true
                val saved = store.load()
                val sameHost = saved != null && HostUrl.sameHost(saved.endpoint, uri.toString())
                if (sameHost) {
                    if (request.isForMainFrame && isAttachmentNavigation(uri)) {
                        startDownload(uri.toString(), null, DownloadNames.mimeFor(uri.lastPathSegment ?: "", null))
                        return true
                    }
                    return false
                }
                if (request.isForMainFrame) {
                    openExternal(uri)
                    return true
                }
                return false
            }

            @SuppressLint("WebViewClientOnReceivedSslError")
            override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
                val saved = store.load()
                val forSavedHost = saved != null && HostUrl.sameHost(saved.endpoint, error.url)
                Log.i(TAG, "ssl error=${error.primaryError} url=${error.url} trust=${saved?.trustSelfSigned}")
                if (forSavedHost && saved!!.trustSelfSigned) {
                    handler.proceed()
                    return
                }
                handler.cancel()
                if (forSavedHost) showBanner(getString(R.string.cert_rejected))
            }

            override fun onPageFinished(view: WebView, url: String?) {
                val saved = store.load() ?: return
                val next = HostUrl.parse(url ?: return) ?: return
                if (!next.host.equals(saved.endpoint.host, ignoreCase = true)) return
                if (next.scheme == saved.endpoint.scheme && next.port == saved.endpoint.port) return
                val updated = saved.copy(endpoint = next)
                store.save(updated)
                binding.hostLabel.text = next.origin()
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (!request.isForMainFrame) return
                showBanner(getString(R.string.page_error, error.description))
            }
        }
        deck.setDownloadListener { url, _, contentDisposition, mimeType, _ ->
            startDownload(url, contentDisposition, mimeType)
        }
    }

    private fun showSetup() {
        val saved = store.load()
        binding.hostInput.setText(saved?.endpoint?.origin().orEmpty())
        binding.trustCheck.isChecked = saved?.trustSelfSigned ?: true
        binding.setupPanel.visibility = View.VISIBLE
        binding.hostButton.text = if (saved == null) getString(R.string.host) else getString(R.string.close)
        binding.hostInput.requestFocus()
    }

    private fun hideSetup() {
        binding.setupPanel.visibility = View.GONE
        binding.hostButton.text = getString(R.string.host)
        hideKeyboard()
    }

    private fun applyPreset(scheme: String, port: Int) {
        val next = HostUrl.retarget(binding.hostInput.text.toString(), scheme, port)
        if (next == null) {
            binding.hostInput.error = getString(R.string.host_required)
        } else {
            binding.hostInput.error = null
            binding.hostInput.setText(next)
            binding.hostInput.setSelection(next.length)
        }
    }

    private fun saveHost() {
        val endpoint = HostUrl.parse(binding.hostInput.text.toString())
        if (endpoint == null) {
            binding.hostInput.error = getString(R.string.host_invalid)
            return
        }
        val saved = SavedHost(endpoint, binding.trustCheck.isChecked)
        store.save(saved)
        hideSetup()
        loadDeck(saved)
    }

    private fun loadDeck(saved: SavedHost) {
        val generation = ++loadGeneration
        binding.hostLabel.text = saved.endpoint.origin()
        binding.banner.visibility = View.GONE
        val html = try {
            assets.open("web_ui.html").bufferedReader(Charsets.UTF_8).use { it.readText() }
        } catch (_: Exception) {
            showBanner(getString(R.string.missing_deck))
            return
        }
        // Document origin is the companion, so location.hostname, secure-context
        // checks, and root-relative /api fetches match a normal browser tab.
        val base = saved.endpoint.origin() + "/"
        binding.deck.loadDataWithBaseURL(base, html, "text/html", "UTF-8", null)
        io.execute {
            val result = client.probe(saved.endpoint, saved.trustSelfSigned)
            runOnUiThread {
                if (generation != loadGeneration || isDestroyed) return@runOnUiThread
                when (result) {
                    Probe.Up -> binding.banner.visibility = View.GONE
                    Probe.Unreachable -> showBanner(getString(R.string.unreachable, saved.endpoint.origin()))
                    is Probe.Tls -> showBanner(getString(R.string.cert_rejected))
                }
            }
        }
    }

    private fun startDownload(url: String, disposition: String?, mime: String?) {
        val saved = store.load() ?: return
        val now = android.os.SystemClock.elapsedRealtime()
        if (url == lastDownloadUrl && now - lastDownloadAt < 1500) return
        lastDownloadUrl = url
        lastDownloadAt = now
        io.execute {
            try {
                val name = client.saveToDownloads(this, url, saved, disposition, mime)
                runOnUiThread {
                    if (!isDestroyed) toast(getString(R.string.saved_download, name))
                }
            } catch (e: Exception) {
                Log.w(TAG, "download failed", e)
                runOnUiThread {
                    if (!isDestroyed) toast(getString(R.string.download_failed, e.message ?: "error"))
                }
            }
        }
    }

    private fun openExternal(uri: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (_: ActivityNotFoundException) {
            toast(R.string.no_browser)
        }
    }

    private fun showBanner(text: String) {
        binding.banner.text = text
        binding.banner.visibility = View.VISIBLE
    }

    private fun hideKeyboard() {
        val imm = getSystemService(InputMethodManager::class.java) ?: return
        imm.hideSoftInputFromWindow(binding.hostInput.windowToken, 0)
    }

    private fun toast(message: Int) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
    }

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private fun isAttachmentNavigation(uri: Uri): Boolean {
        val path = uri.path ?: return false
        return path.endsWith(".wav", ignoreCase = true) ||
            path.endsWith(".png", ignoreCase = true) && path.contains("/api/audio/")
    }

    private companion object {
        const val TAG = "ZothLattice"
    }
}
