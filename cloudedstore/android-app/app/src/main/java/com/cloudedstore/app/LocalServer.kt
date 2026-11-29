package com.cloudedstore.app

import fi.iki.elonen.NanoHTTPD
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.security.SecureRandom
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.locks.ReentrantLock

/**
 * A lightweight, self-contained HTTP file-upload & sharing server that runs
 * directly inside the Android app, so the phone itself acts as the cloud node
 * without needing Termux or any external server.
 *
 * It mirrors the Python backend's API so the same dashboard works everywhere:
 *   GET  /                     dashboard UI
 *   GET  /api/status
 *   GET  /api/files
 *   POST /api/upload           multipart upload
 *   GET  /api/download?filename=
 *   POST /api/share/{filename}
 *   DELETE /api/files/{filename}
 *   GET  /s/{token}            public download
 */
class LocalServer(
    private val storageDir: File,
    private val port: Int = 8000
) : NanoHTTPD(port) {

    private val lock = ReentrantLock()
    private val tokenRandom = SecureRandom()
    private val tokenAlphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"

    private val uploadsDir: File by lazy { File(storageDir, "uploads").apply { mkdirs() } }
    private val linksDir: File by lazy { File(storageDir, "public_links").apply { mkdirs() } }
    private val linksFile: File get() = File(linksDir, "links.json")
    private val configFile: File get() = File(storageDir, "config.json")

    init {
        uploadsDir.mkdirs()
        linksDir.mkdirs()
        if (!configFile.exists()) configFile.writeText("""{"pin":""}""")
        if (!linksFile.exists()) linksFile.writeText("{}")
    }

    // ------------------------------------------------------------------ helpers
    private fun json(text: String, status: Response.Status = Response.Status.OK): Response =
        newFixedLengthResponse(status, "application/json; charset=utf-8", text)

    private fun text(body: String, status: Response.Status = Response.Status.OK): Response =
        newFixedLengthResponse(status, "text/plain; charset=utf-8", body)

    private fun sanitize(name: String): String {
        val cleaned = name.replace("\\", "/").substringAfterLast('/')
            .replace("\x00", "").trim().trim('.')
        return cleaned.ifEmpty { "file" }
    }

    private fun newToken(): String {
        val existing = links()
        var token: String
        do {
            token = (1..8).joinToString("") { tokenAlphabet[tokenRandom.nextInt(tokenAlphabet.length)] }
        } while (existing.values().contains(token))
        return token
    }

    private fun links(): Map<String, String> {
        lock.lock()
        try {
            if (!linksFile.exists()) return emptyMap()
            val obj = JSONObject(linksFile.readText())
            return obj.keys().asSequence().associateWith { obj.getString(it) }
        } catch (e: Exception) {
            return emptyMap()
        } finally {
            lock.unlock()
        }
    }

    private fun saveLinks(map: Map<String, String>) {
        lock.lock()
        try {
            val obj = JSONObject()
            map.forEach { (k, v) -> obj.put(k, v) }
            linksFile.writeText(obj.toString())
        } finally {
            lock.unlock()
        }
    }

    private fun config(): JSONObject {
        lock.lock()
        try {
            if (!configFile.exists()) return JSONObject("""{"pin":""}""")
            return JSONObject(configFile.readText())
        } finally {
            lock.unlock()
        }
    }

    private fun checkPin(session: IHTTPSession, cfg: JSONObject): Boolean {
        val expected = cfg.optString("pin", "").trim()
        if (expected.isEmpty()) return true
        val provided = session.headers["pin"] ?: session.parms["pin"]
        return provided == expected
    }

    private fun notFound(msg: String = "Not found"): Response =
        text(msg, Response.Status.NOT_FOUND)

    // ------------------------------------------------------------------ serve
    override fun serve(session: IHTTPSession): Response {
        val method = session.method
        val uri = session.uri

        try {
            // public share route — always open
            if (method == Method.GET && uri.startsWith("/s/")) {
                return handlePublicDownload(session, uri.substringAfter("/s/"))
            }

            // dashboard + status — always open
            if (method == Method.GET && uri == "/") return Response(
                Response.Status.OK, "text/html; charset=utf-8", DASHBOARD_HTML
            )
            if (method == Method.GET && uri == "/api/status") return json(statusJson())

            // everything below requires the dashboard
            val cfg = config()
            if (!checkPin(session, cfg)) {
                return json(JSONObject().put("detail", "Invalid or missing PIN").toString(),
                    Response.Status.UNAUTHORIZED)
            }

            when {
                method == Method.GET && uri == "/api/files" -> return json(filesJson())
                method == Method.POST && uri == "/api/upload" -> return handleUpload(session)
                method == Method.GET && uri.startsWith("/api/download") ->
                    return handleDownload(session, uri.substringAfter("filename="))
                method == Method.POST && uri.startsWith("/api/share/") ->
                    return handleShare(uri.substringAfter("/api/share/"))
                method == Method.DELETE && uri.startsWith("/api/files/") ->
                    return handleDelete(uri.substringAfter("/api/files/"))
                else -> return notFound()
            }
        } catch (e: Exception) {
            return text("Server error: ${e.message}", Response.Status.INTERNAL_ERROR)
        }
    }

    private fun statusJson(): String = JSONObject()
        .put("name", "CloudedStore")
        .put("port", port)
        .put("storage", storageDir.absolutePath)
        .put("pin_enabled", config().optString("pin", "").isNotEmpty())
        .toString()

    private fun filesJson(): String {
        val arr = JSONArray()
        val fmt = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply { timeZone = java.util.TimeZone.getTimeZone("UTC") }
        lock.lock()
        try {
            val links = links()
            uploadsDir.listFiles()?.sortedByDescending { it.lastModified() }?.forEach { f ->
                if (!f.isFile) return@forEach
                arr.put(JSONObject()
                    .put("filename", f.name)
                    .put("size", f.length())
                    .put("uploaded_at", fmt.format(Date(f.lastModified())))
                    .put("share_token", links[f.name] ?: JSONObject.NULL))
            }
        } finally {
            lock.unlock()
        }
        return JSONObject().put("files", arr).toString()
    }

    private fun handleUpload(session: IHTTPSession): Response {
        val files = HashMap<String, String>()
        session.parseBody(files)
        val tempPath = files["file"]
        val originalName = session.parms["file"] ?: "upload.bin"
        if (tempPath.isNullOrEmpty()) return json(JSONObject().put("detail", "No file received"))

        val target = File(uploadsDir, sanitize(originalName))
        try {
            File(tempPath).copyTo(target, overwrite = true)
        } catch (e: Exception) {
            return text("Upload failed: ${e.message}", Response.Status.INTERNAL_ERROR)
        }
        return json(JSONObject().put("ok", true).put("filename", target.name).put("size", target.length()))
    }

    private fun handleDownload(session: IHTTPSession, rawName: String): Response {
        val name = sanitize(rawName)
        val f = File(uploadsDir, name)
        if (!f.isFile) return notFound()
        val response = newFixedLengthResponse(Response.Status.OK, "application/octet-stream", FileInputStream(f))
        response.addHeader("Content-Disposition", "attachment; filename=\"${f.name}\"")
        return response
    }

    private fun handleShare(rawName: String): Response {
        val name = sanitize(rawName)
        val f = File(uploadsDir, name)
        if (!f.isFile) return notFound()
        val token = newToken()
        val links = links().toMutableMap()
        links[name] = token
        saveLinks(links)
        return json(JSONObject().put("ok", true).put("filename", name).put("token", token).put("url", "/s/$token"))
    }

    private fun handleDelete(rawName: String): Response {
        val name = sanitize(rawName)
        val f = File(uploadsDir, name)
        if (!f.isFile) return notFound()
        f.delete()
        val links = links().toMutableMap()
        links.remove(name)
        saveLinks(links)
        return json(JSONObject().put("ok", true).put("filename", name))
    }

    private fun handlePublicDownload(session: IHTTPSession, token: String): Response {
        if (token.length != 8) return notFound()
        val links = links()
        val name = links.entries.firstOrNull { it.value == token }?.key ?: return notFound()
        val f = File(uploadsDir, name)
        if (!f.isFile) return notFound()
        val response = newFixedLengthResponse(Response.Status.OK, "application/octet-stream", FileInputStream(f))
        response.addHeader("Content-Disposition", "attachment; filename=\"${f.name}\"")
        return response
    }

    companion object {
        private const val DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CloudedStore</title>
<style>
  :root{--bg:#0b0f17;--panel:#121826;--line:#232c42;--text:#e6ebf5;--muted:#8b97b1;--accent:#5b8cff;--accent2:#38d39f;--danger:#ff5c7a}
  *{box-sizing:border-box}body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
    background:radial-gradient(1200px 600px at 70% -10%,#1a2238 0%,var(--bg) 55%);color:var(--text);min-height:100vh}
  .wrap{max-width:900px;margin:0 auto;padding:22px 14px 80px}
  header{display:flex;align-items:center;gap:12px;margin-bottom:18px}
  .logo{width:40px;height:40px;border-radius:11px;background:linear-gradient(135deg,var(--accent),var(--accent2));
    display:grid;place-items:center;font-weight:800;color:#06122b}
  h1{font-size:18px;margin:0}.sub{color:var(--muted);font-size:12px}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px;margin-top:16px}
  h2{margin:0 0 4px;font-size:14px}.hint{color:var(--muted);font-size:12px;margin:0 0 14px}
  .drop{border:2px dashed var(--line);border-radius:14px;padding:28px 14px;text-align:center;cursor:pointer;color:var(--muted);background:#171f31}
  .drop:hover,.drop.over{border-color:var(--accent);color:var(--text)}
  input[type=file]{display:none}
  .progress{height:9px;background:#171f31;border-radius:999px;overflow:hidden;margin-top:12px;display:none}
  .progress>div{height:100%;width:0;background:linear-gradient(90deg,var(--accent),var(--accent2))}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th{color:var(--muted);font-size:11px;text-transform:uppercase;padding:8px;border-bottom:1px solid var(--line)}
  td{padding:10px 6px;border-bottom:1px solid var(--line);vertical-align:middle}
  tr:last-child td{border-bottom:none}
  .fname{font-weight:600;word-break:break-all}.fmeta{color:var(--muted);font-size:11px;margin-top:2px}
  button{cursor:pointer;border:1px solid var(--line);background:#171f31;color:var(--text);padding:7px 11px;border-radius:9px;font-size:12px}
  button:hover{border-color:var(--accent)}button.primary{background:linear-gradient(135deg,var(--accent),#4f77e6);border:none;color:#06122b;font-weight:700}
  button.danger:hover{border-color:var(--danger);color:var(--danger)}
  .empty{color:var(--muted);text-align:center;padding:20px 0}
  .toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%) translateY(20px);background:#171f31;border:1px solid var(--line);
    padding:10px 16px;border-radius:11px;opacity:0;pointer-events:none;transition:.25s;font-size:13px}
  .toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
  .mono{font-family:ui-monospace,Menlo,Consolas,monospace}
</style></head><body><div class="wrap">
  <header><div class="logo">CS</div><div><h1>CloudedStore</h1><div class="sub">Embedded local node</div></div></header>
  <div class="card"><h2>Upload</h2><p class="hint">Drag &amp; drop or tap to choose files.</p>
    <div class="drop" id="drop">Drop files here</div><input type="file" id="fi" multiple>
    <div class="progress" id="prog"><div id="bar"></div></div></div>
  <div class="card"><h2>Your files</h2><p class="hint">Share links work for anyone with the link.</p>
    <div id="wrap"></div></div>
</div><div class="toast" id="toast"></div>
<script>
var PIN=null;
function $(id){return document.getElementById(id);}
function toast(m){var t=$("toast");t.textContent=m;t.classList.add("show");setTimeout(function(){t.classList.remove("show");},1900);}
function esc(s){return String(s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c];});}
function fmt(b){if(b<1024)return b+" B";var u=["KB","MB","GB","TB"],i=-1;do{b/=1024;i++}while(b>=1024&&i<3);return b.toFixed(1)+" "+u[i];}
function api(path,opts){opts=opts||{};var h=opts.headers||{};if(PIN)h["pin"]=PIN;
  return fetch(path,{method:opts.method||"GET",headers:h,body:opts.body}).then(function(r){
    if(r.status===401){toast("PIN required");throw new Error("pin");}
    if(!r.ok){return r.json().catch(function(){return{detail:"failed"};}).then(function(d){throw new Error(d.detail||"failed");});}
    return r.json();});}
function loadFiles(){api("/api/files").then(function(d){
  var files=d.files||[];var w=$("wrap");
  if(!files.length){w.innerHTML='<div class="empty">No files yet — upload something above.</div>';return;}
  var rows=files.map(function(f){
    var share=f.share_token?('<span class="mono" style="color:var(--accent2)">/s/'+esc(f.share_token)+'</span> '+
      '<button onclick="copyLink(\\''+esc(f.filename)+'\\')">Copy</button>')
      :'<button onclick="shareFile(\\''+esc(f.filename)+'\\')">Generate</button>';
    return '<tr><td><div class="fname">'+esc(f.filename)+'</div><div class="fmeta">'+fmt(f.size)+'</div></td>'+
      '<td>'+fmt(f.size)+'</td>'+
      '<td><div class="fmeta">'+esc(f.uploaded_at)+'</div></td>'+
      '<td>'+share+'</td>'+
      '<td style="white-space:nowrap">'+
      '<a href="/api/download?filename='+encodeURIComponent(f.filename)+'"><button>Download</button></a> '+
      '<button class="danger" onclick="del(\\''+esc(f.filename)+'\\')">Delete</button></td></tr>';}).join("");
  w.innerHTML='<table><thead><tr><th>File</th><th>Size</th><th>Uploaded</th><th>Share</th><th></th></tr></thead><tbody>'+rows+'</tbody></table>';
}).catch(function(){});}
var drop=$("drop"),fi=$("fi");
drop.onclick=function(){fi.click();};
drop.ondragover=function(e){e.preventDefault();drop.classList.add("over");};
drop.ondragleave=function(){drop.classList.remove("over");};
drop.ondrop=function(e){e.preventDefault();drop.classList.remove("over");if(e.dataTransfer.files.length)uploadAll(e.dataTransfer.files);};
fi.onchange=function(){if(fi.files.length)uploadAll(fi.files);};
function uploadAll(list){
  $("prog").style.display="block";$("bar").style.width="0%";var done=0;
  Array.prototype.forEach.call(list,function(file){
    var fd=new FormData();fd.append("file",file);
    var xhr=new XMLHttpRequest();xhr.open("POST","/api/upload");
    xhr.upload.onprogress=function(e){if(e.lengthComputable){$("bar").style.width=Math.min(100,(done+e.loaded/e.total)/list.length*100)+"%";}};
    xhr.onload=function(){done++;if(xhr.status===201){toast("Uploaded: "+file.name);loadFiles();}
      else{toast("Failed: "+file.name);}if(done===list.length)$("prog").style.display="none";};
    xhr.onerror=function(){done++;if(done===list.length)$("prog").style.display="none";};
    xhr.send(fd);});
}
function shareFile(name){api("/api/share/"+encodeURIComponent(name),{method:"POST"}).then(function(r){toast("Link: /s/"+r.token);loadFiles();}).catch(function(e){toast(e.message);});}
function copyLink(name){api("/api/share/"+encodeURIComponent(name),{method:"POST"}).then(function(r){
  var url=location.origin+"/s/"+r.token;if(navigator.clipboard){navigator.clipboard.writeText(url);}toast("Link: "+url);loadFiles();}).catch(function(e){toast(e.message);});}
function del(name){if(!confirm("Delete "+name+"?"))return;api("/api/files/"+encodeURIComponent(name),{method:"DELETE"}).then(function(){toast("Deleted");loadFiles();}).catch(function(e){toast(e.message);});}
loadFiles();
</script></body></html>"""
    }
}
