package dev.filamenttracker

import android.app.AlertDialog
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.net.Uri
import android.nfc.NfcAdapter
import android.nfc.Tag
import android.nfc.tech.MifareClassic
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.EditText
import android.widget.FrameLayout
import androidx.activity.ComponentActivity
import androidx.activity.addCallback
import androidx.activity.result.contract.ActivityResultContracts
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

class MainActivity : ComponentActivity() {

    private sealed class Mode {
        object Idle : Mode()
        object Scan : Mode()
        class Write(val job: TagJob) : Mode()
        class Verify(val job: TagJob) : Mode()
    }

    private lateinit var web: WebView
    private var nfc: NfcAdapter? = null
    @Volatile private var mode: Mode = Mode.Idle
    private var resumed = false
    private var fileCallback: ValueCallback<Array<Uri>>? = null

    private val prefs by lazy { getSharedPreferences("settings", MODE_PRIVATE) }

    private val pickFiles = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        fileCallback?.onReceiveValue(uris.toTypedArray())
        fileCallback = null
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        nfc = NfcAdapter.getDefaultAdapter(this)

        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0) {
            WebView.setWebContentsDebuggingEnabled(true)
        }
        web = WebView(this)
        web.layoutParams = FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        setContentView(web)

        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.addJavascriptInterface(Bridge(), "AndroidNfc")
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val server = serverUrl()?.let(Uri::parse) ?: return false
                val url = request.url
                if (url.scheme == server.scheme && url.host == server.host && url.port == server.port) return false
                // Spoolman and any other link: open in the normal browser.
                startActivity(Intent(Intent.ACTION_VIEW, url))
                return true
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) showOffline(error.description?.toString() ?: "unknown error")
            }
        }
        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams,
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                pickFiles.launch("*/*")
                return true
            }
        }
        web.setDownloadListener { url, _, _, _, _ ->
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        }
        onBackPressedDispatcher.addCallback(this) {
            if (web.canGoBack()) web.goBack() else finish()
        }

        val url = serverUrl()
        if (url == null) askServer(firstRun = true) else web.loadUrl(url)
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        if (mode != Mode.Idle) enableReader()
    }

    override fun onPause() {
        resumed = false
        nfc?.disableReaderMode(this)
        super.onPause()
    }

    // Server URL ---------------------------------------------------------------------------
    private fun serverUrl(): String? = prefs.getString("server_url", null)

    private fun askServer(firstRun: Boolean) {
        val input = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setText(serverUrl() ?: "http://192.168.1.10:7913")
            setSelection(text.length)
        }
        val container = FrameLayout(this).apply {
            val pad = (20 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, 0)
            addView(input)
        }
        AlertDialog.Builder(this)
            .setTitle("Filament Tracker server")
            .setMessage("Address of the web UI running in Docker (port 7913).")
            .setView(container)
            .setCancelable(!firstRun)
            .setPositiveButton("Connect") { _, _ ->
                var url = input.text.toString().trim().trimEnd('/')
                if (!url.startsWith("http://") && !url.startsWith("https://")) url = "http://$url"
                prefs.edit().putString("server_url", url).apply()
                web.clearHistory()
                web.loadUrl(url)
            }
            .apply { if (!firstRun) setNegativeButton("Cancel", null) }
            .show()
    }

    private fun showOffline(reason: String) {
        val url = JSONObject.quote(serverUrl() ?: "")
        val html = """
            <html><head><meta name="viewport" content="width=device-width,initial-scale=1">
            <style>body{font-family:sans-serif;padding:32px 20px;background:#16181d;color:#e9eaec}
            button{font-size:16px;padding:10px 16px;margin:6px 6px 0 0;border-radius:10px;border:0;background:#4fbf9f}
            .m{color:#9aa0a8}</style></head><body>
            <h2>Can't reach the server</h2>
            <p class="m">${android.text.Html.escapeHtml(serverUrl() ?: "")}<br>${android.text.Html.escapeHtml(reason)}</p>
            <p class="m">Check that the Docker containers are running and the phone is on the same network.</p>
            <button onclick='location.href=$url'>Retry</button>
            <button onclick="AndroidNfc.changeServer()">Change server</button>
            </body></html>
        """.trimIndent()
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null)
    }

    // NFC ------------------------------------------------------------------------------------
    private fun enableReader() {
        val adapter = nfc ?: return
        if (!resumed) return
        val extras = Bundle().apply { putInt(NfcAdapter.EXTRA_READER_PRESENCE_CHECK_DELAY, 250) }
        adapter.enableReaderMode(
            this,
            { tag -> onTag(tag) },
            NfcAdapter.FLAG_READER_NFC_A or NfcAdapter.FLAG_READER_SKIP_NDEF_CHECK,
            extras,
        )
    }

    private fun startMode(m: Mode) {
        val adapter = nfc
        if (adapter == null) {
            emit(JSONObject().put("type", "error").put("message", "This phone has no NFC."))
            return
        }
        if (!adapter.isEnabled) {
            emit(JSONObject().put("type", "error").put("message", "NFC is turned off. Turn it on, then try again."))
            runOnUiThread { startActivity(Intent(Settings.ACTION_NFC_SETTINGS)) }
            return
        }
        mode = m
        runOnUiThread { enableReader() }
    }

    private fun stopMode() {
        mode = Mode.Idle
        runOnUiThread { if (resumed) nfc?.disableReaderMode(this) }
    }

    /** Runs on the NFC reader thread, so blocking tag I/O is fine here. */
    private fun onTag(tag: Tag) {
        when (val m = mode) {
            is Mode.Scan -> {
                val isMfc = tag.techList.contains(MifareClassic::class.java.name)
                emit(
                    JSONObject().put("type", "scanned").put("uid", tag.id.toHex())
                        .put("mifareClassic", isMfc).put("techs", JSONArray(tag.techList.map { it.substringAfterLast('.') }))
                )
                stopMode()
            }
            is Mode.Write -> try {
                TagWriter.write(tag, m.job, ::fetchOldKeys) { step, total, msg ->
                    emit(JSONObject().put("type", "progress").put("step", step).put("total", total).put("message", msg))
                }
                mode = Mode.Idle
                emit(JSONObject().put("type", "written").put("uid", m.job.uid))
            } catch (e: TagException) {
                // Stay in write mode: tapping again resumes where it stopped.
                emit(JSONObject().put("type", "error").put("message", e.message + "\n\nTap the tag again to retry."))
            }
            is Mode.Verify -> try {
                val problems = TagWriter.verify(tag, m.job)
                emit(
                    JSONObject().put("type", "verified").put("ok", problems.isEmpty())
                        .put("message", problems.joinToString("; "))
                )
                stopMode()
            } catch (e: TagException) {
                emit(JSONObject().put("type", "error").put("message", e.message + "\n\nTap again to retry the check."))
            }
            Mode.Idle -> Unit
        }
    }

    /** Keys of a tag this app wrote before (for reusing it). Runs on the NFC thread, so blocking is fine. */
    private fun fetchOldKeys(uid: String): List<Pair<ByteArray, ByteArray>>? {
        val base = serverUrl() ?: return null
        return try {
            val conn = URL("$base/api/tags/$uid/keys").openConnection() as HttpURLConnection
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            if (conn.responseCode != 200) return null
            val keys = JSONObject(conn.inputStream.bufferedReader().use { it.readText() }).getJSONArray("keys")
            if (keys.length() != 16) return null
            (0 until 16).map {
                val k = keys.getJSONObject(it)
                hexToBytes(k.getString("a")) to hexToBytes(k.getString("b"))
            }
        } catch (e: Exception) {
            null
        }
    }

    private fun emit(event: JSONObject) {
        runOnUiThread { web.evaluateJavascript("window.nfcEvent && window.nfcEvent($event)", null) }
    }

    // JavaScript bridge ------------------------------------------------------------------------
    inner class Bridge {
        @JavascriptInterface
        fun info(): String = JSONObject()
            .put("nfc", nfc != null)
            .put("enabled", nfc?.isEnabled == true)
            .put("mifareClassic", packageManager.hasSystemFeature("com.nxp.mifare"))
            .put("version", packageManager.getPackageInfo(packageName, 0).versionName)
            .toString()

        @JavascriptInterface
        fun writeTag(json: String) {
            try {
                startMode(Mode.Write(TagJob.parse(json)))
            } catch (e: Exception) {
                emit(JSONObject().put("type", "error").put("message", e.message ?: "Invalid dump"))
            }
        }

        @JavascriptInterface
        fun verifyTag(json: String) {
            try {
                startMode(Mode.Verify(TagJob.parse(json)))
            } catch (e: Exception) {
                emit(JSONObject().put("type", "error").put("message", e.message ?: "Invalid dump"))
            }
        }

        @JavascriptInterface
        fun scanTag() = startMode(Mode.Scan)

        @JavascriptInterface
        fun cancel() = stopMode()

        @JavascriptInterface
        fun changeServer() = runOnUiThread { askServer(firstRun = false) }
    }
}
