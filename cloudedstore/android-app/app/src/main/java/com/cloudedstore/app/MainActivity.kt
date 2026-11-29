package com.cloudedstore.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.ValueCallback
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.core.content.FileProvider
import java.io.File
import java.io.FileOutputStream

/**
 * CloudedStore Android wrapper.
 *
 * On first launch it creates the CloudedStore/uploads and CloudedStore/public_links
 * directory structure in the app's external storage. It then offers two modes:
 *   1. Connect to an existing local/tunnel server URL, or
 *   2. Run an embedded NanoHTTPD server so the phone itself is the cloud node.
 *
 * The WebView handles <input type="file"> natively via onShowFileChooser.
 */
class MainActivity : Activity() {

    private lateinit var webView: WebView
    private lateinit var urlInput: EditText
    private lateinit var connectBtn: Button
    private lateinit var localBtn: Button
    private lateinit var statusText: TextView

    private var localServer: LocalServer? = null
    private var filePathCallback: ValueCallback<Array<Uri>>? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // --- 1. automatic storage structure in external app storage ---
        val storageDir = File(getExternalFilesDir(null), "CloudedStore").apply { mkdirs() }
        File(storageDir, "uploads").mkdirs()
        File(storageDir, "public_links").mkdirs()
        File(storageDir, "config.json").takeIf { !it.exists() }?.writeText("""{"pin":""}""")
        File(storageDir, "public_links/links.json").takeIf { !it.exists() }?.writeText("{}")

        setContentView(R.layout.activity_main)
        webView = findViewById(R.id.webView)
        urlInput = findViewById(R.id.serverUrl)
        connectBtn = findViewById(R.id.connectBtn)
        localBtn = findViewById(R.id.localBtn)
        statusText = findViewById(R.id.statusText)

        // --- 2. webview setup ---
        @SuppressLint("SetJavaScriptEnabled")
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = true
            allowContentAccess = true
            mediaPlaybackRequiresUserGesture = false
        }
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean = false
        }
        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView,
                filePathCallback: ValueCallback<Array<Uri>>,
                fileChooserParams: FileChooserParams,
            ): Boolean {
                // hand the callback to onActivityResult and launch the system picker
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                return launchPicker(fileChooserParams.isMultipleSelectionEnabled)
            }
        }

        // --- 3. connection controls ---
        connectBtn.setOnClickListener {
            val url = urlInput.text.toString().trim().trimEnd('/')
            if (url.isNotEmpty()) {
                webView.loadUrl(url)
                showStatus("Opening $url")
            }
        }
        localBtn.setOnClickListener {
            if (localServer?.isAlive == true) stopLocalServer() else startLocalServer()
        }

        // auto-start the embedded server on first launch for zero-config usage
        startLocalServer()
    }

    private fun startLocalServer() {
        if (localServer?.isAlive == true) return
        val storageDir = File(getExternalFilesDir(null), "CloudedStore")
        val server = LocalServer(storageDir, port = 8000)
        try {
            server.start()
            localServer = server
            localBtn.text = getString(R.string.stop_local)
            val url = "http://127.0.0.1:${server.listeningPort}"
            showStatus(getString(R.string.local_running, "127.0.0.1", server.listeningPort))
            urlInput.setText(url)
            webView.loadUrl(url)
        } catch (e: Exception) {
            showStatus("Local server failed: ${e.message}")
        }
    }

    private fun stopLocalServer() {
        localServer?.let {
            try { it.stop() } catch (_: Exception) { }
            localServer = null
        }
        localBtn.text = getString(R.string.start_local)
        showStatus("Local server stopped")
    }

    private fun showStatus(msg: String) {
        statusText.text = msg
        statusText.visibility = TextView.VISIBLE
    }

    /** Launches the system file picker for WebView file inputs. */
    private fun launchPicker(multiple: Boolean): Boolean {
        val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multiple)
        }
        startActivityForResult(Intent.createChooser(intent, "Choose files"), FILE_CHOOSER_CODE)
        return true
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != FILE_CHOOSER_CODE) return

        val uris = ArrayList<Uri>()
        data?.let {
            data.clipData?.let { clip ->
                for (i in 0 until clip.itemCount) uris.add(clip.getItemAt(i))
            }
            if (uris.isEmpty()) data.data?.let { uris.add(it) }
        }

        val granted = uris.map { copyToCache(it) }.map { f ->
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", f)
            grantUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            uri
        }

        filePathCallback?.onReceiveValue(granted.toTypedArray())
        filePathCallback = null
    }

    /** Copies a picked content Uri into the app cache and returns a readable File. */
    private fun copyToCache(uri: Uri): File {
        val raw = uri.lastPathSegment ?: "file"
        val name = raw.substringAfterLast('/').substringAfterLast(':')
        val dir = File(cacheDir, "chosen").apply { mkdirs() }
        val target = File(dir, "$name-${System.currentTimeMillis()}")
        contentResolver.openInputStream(uri)?.use { input ->
            FileOutputStream(target).use { output -> input.copyTo(output) }
        } ?: target.createNewFile()
        return target
    }

    override fun onDestroy() {
        filePathCallback?.onReceiveValue(null)
        localServer?.let { try { it.stop() } catch (_: Exception) { } }
        webView.destroy()
        super.onDestroy()
    }

    companion object {
        private const val FILE_CHOOSER_CODE = 1
    }
}
