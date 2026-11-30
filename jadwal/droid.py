from __future__ import annotations

import os
import queue
import threading
import time

from . import settings as cfg

# Deteksi Android
ON_ANDROID = "ANDROID_ARGUMENT" in os.environ

# Konstanta tombol kembali dan latar WebView
KEYCODE_BACK = 4
LATAR_WEBVIEW = "#121212"
LATAR_WEBVIEW_TERANG = "#f6f8fc"
ACTION_UP = 1
# Nama gaya splash sistem (android_res/values-v31/jadwal_splash.xml)
SPLASH_GELAP = "JadwalSplashDark"
SPLASH_TERANG = "JadwalSplashLight"
# State hook WebView dan antrean tugas
_hooked = None
_keep = []
_tidy_job = None
_last_back = [0]
_latar = [None]
_tasks = queue.Queue()
_main_id = [None]


# Activity utama Android
def _activity():
    from jnius import autoclass
    return autoclass("org.kivy.android.PythonActivity").mActivity


# Tugas untuk thread utama
class _Task:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args
        self.done, self.result, self.error = threading.Event(), None, None


# Jalankan fungsi di thread utama Android
def run_on_main(fn, *args, wait: bool = True, timeout: float = 30.0):
    if not ON_ANDROID or _main_id[0] is None or threading.get_ident() == _main_id[0]:
        return fn(*args)
    task = _Task(fn, args)
    _tasks.put(task)
    if not wait:
        return None
    if not task.done.wait(timeout):
        raise TimeoutError("Android tidak merespons (thread utama sibuk).")
    if task.error is not None:
        raise task.error
    return task.result


# Loop thread utama: tugas dan pasang hook
def main_loop(stop: threading.Event | None = None) -> None:
    _main_id[0] = threading.get_ident()
    try:
        try:
            _activity()
        except Exception as err:
            print("main_loop: activity belum siap:", err)
        else:
            _terapkan_splash_aman(nama_splash(cfg.read_theme()))
        next_hook = 0.0
        while stop is None or not stop.is_set():
            try:
                task = _tasks.get(timeout=max(0.05, min(1.0, next_hook - time.monotonic())))
            except queue.Empty:
                task = None
            if task is not None:
                try:
                    task.result = task.fn(*task.args)
                except BaseException as err:
                    task.error = err
                task.done.set()
            if time.monotonic() >= next_hook:
                try:
                    ok = _hook_once()
                except Exception as err:
                    print("install_back_hook:", err)
                    ok = False
                next_hook = time.monotonic() + (3 if ok else 0.5)
    finally:
        _main_id[0] = None


# Nama gaya splash sesuai tema
def nama_splash(theme: str) -> str:
    return SPLASH_TERANG if theme == "light" else SPLASH_GELAP


# Pilih tema splash sistem untuk peluncuran berikutnya (Android 13+); tidak menunggu dan tidak pernah gagal
def apply_splash_theme(theme: str | None = None) -> None:
    if not ON_ANDROID:
        return
    nama = nama_splash(theme if theme is not None else cfg.read_theme())
    try:
        run_on_main(_terapkan_splash_aman, nama, wait=False)
    except Exception as err:
        print("splash_theme:", err)


# Terapkan splash, galat hanya dicatat
def _terapkan_splash_aman(nama: str) -> None:
    try:
        _terapkan_splash(nama)
    except Exception as err:
        print("splash_theme:", err)


# SplashScreen.setSplashScreenTheme (API 33): sistem mengingatnya untuk peluncuran berikutnya
def _terapkan_splash(nama: str) -> None:
    from jnius import autoclass
    if autoclass("android.os.Build$VERSION").SDK_INT < 33:
        return
    activity = _activity()
    res_id = activity.getResources().getIdentifier(nama, "style", activity.getPackageName())
    if res_id:
        activity.getSplashScreen().setSplashScreenTheme(res_id)


# Simpan file ke folder Download
def save_to_downloads(name: str, data: bytes, mime: str) -> None:
    run_on_main(_save_to_downloads, name, data, mime)


# Simpan file lewat MediaStore
def _save_to_downloads(name: str, data: bytes, mime: str) -> None:
    from jnius import autoclass
    if autoclass("android.os.Build$VERSION").SDK_INT < 29:
        raise OSError("Menyimpan ke Downloads butuh Android 10 atau lebih baru.")
    ContentValues = autoclass("android.content.ContentValues")
    Columns = autoclass("android.provider.MediaStore$MediaColumns")
    Downloads = autoclass("android.provider.MediaStore$Downloads")
    Environment = autoclass("android.os.Environment")

    resolver = _activity().getContentResolver()
    values = ContentValues()
    values.put(Columns.DISPLAY_NAME, name)
    values.put(Columns.MIME_TYPE, mime)
    values.put(Columns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
    uri = resolver.insert(Downloads.EXTERNAL_CONTENT_URI, values)
    if uri is None:
        raise OSError("Android menolak membuat file di Downloads.")
    out = resolver.openOutputStream(uri)
    try:
        out.write(data)
        out.flush()
    finally:
        out.close()


# Ubah gambar yang dikenali Android (HEIC/HEIF, AVIF, dll.) jadi JPEG lewat dekoder bawaan Android
def decode_gambar(data: bytes) -> bytes:
    import tempfile
    from jnius import autoclass
    if autoclass("android.os.Build$VERSION").SDK_INT < 28:
        raise OSError("Format foto ini butuh Android 9 atau lebih baru.")
    ImageDecoder = autoclass("android.graphics.ImageDecoder")
    Berkas = autoclass("java.io.File")
    Keluar = autoclass("java.io.FileOutputStream")
    Format = autoclass("android.graphics.Bitmap$CompressFormat")
    fd_masuk, masuk = tempfile.mkstemp(suffix=".img")
    fd_keluar, keluar = tempfile.mkstemp(suffix=".jpg")
    os.close(fd_keluar)
    try:
        with os.fdopen(fd_masuk, "wb") as fh:
            fh.write(data)
        bitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(Berkas(masuk)))
        aliran = Keluar(keluar)
        try:
            berhasil = bitmap.compress(Format.JPEG, 90, aliran)
            aliran.flush()
        finally:
            aliran.close()
        if not berhasil:
            raise OSError("Android gagal mengubah foto.")
        with open(keluar, "rb") as fh:
            return fh.read()
    finally:
        for jalur in (masuk, keluar):
            try:
                os.unlink(jalur)
            except OSError:
                pass


# Paket WhatsApp yang dicoba berurutan: WhatsApp biasa, lalu WhatsApp Business
WHATSAPP_PAKET = ("com.whatsapp", "com.whatsapp.w4b")
FOLDER_FOTO = "Pictures/Reimburse"


# Kirim foto dan teks ke WhatsApp lewat menu bagikan Android
def share_whatsapp(name: str, data: bytes, mime: str, text: str) -> str:
    return run_on_main(_share_whatsapp, name, data, mime, text)


# Kirim teks saja (total reimburse) ke WhatsApp; teksnya juga disalin ke papan klip
def share_whatsapp_teks(text: str) -> str:
    return run_on_main(_share_teks, text)


# Teks ikut di tautan whatsapp://send (bukan di extra Intent), jadi WhatsApp selalu menerima isinya dan langsung
# menampilkan daftar kontak; teks juga sudah ada di papan klip sebagai cadangan (tinggal tempel)
def _share_teks(text: str) -> str:
    from urllib.parse import quote
    from jnius import autoclass, cast
    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")
    activity = _activity()
    _salin_teks(text)

    def tautan():
        niat = Intent(Intent.ACTION_VIEW)
        niat.setData(Uri.parse("whatsapp://send?text=" + quote(text, safe="")))
        return niat

    for paket in WHATSAPP_PAKET:
        niat = tautan()
        niat.setPackage(paket)
        try:
            activity.startActivity(niat)
            return paket
        except Exception:
            continue

    # WhatsApp tidak ditemukan: menu bagikan biasa; teks dikirim sebagai CharSequence Java yang jelas
    String = autoclass("java.lang.String")

    def buat():
        niat = Intent(Intent.ACTION_SEND)
        niat.setType("text/plain")
        niat.putExtra(Intent.EXTRA_TEXT, cast("java.lang.CharSequence", String(text)))
        return niat

    return _buka_whatsapp(Intent, buat, activity)


# Simpan foto ke MediaStore agar WhatsApp bisa membacanya (tanpa izin tambahan); salinan lama dengan nama sama diganti
def _uri_foto(name: str, data: bytes, mime: str):
    from jnius import autoclass
    ContentValues = autoclass("android.content.ContentValues")
    Columns = autoclass("android.provider.MediaStore$MediaColumns")
    Gambar = autoclass("android.provider.MediaStore$Images$Media")
    ContentUris = autoclass("android.content.ContentUris")

    resolver = _activity().getContentResolver()
    try:
        cursor = resolver.query(Gambar.EXTERNAL_CONTENT_URI, ["_id"], "_display_name=? AND relative_path=?",
                                [name, FOLDER_FOTO + "/"], None)
        if cursor is not None:
            try:
                while cursor.moveToNext():
                    resolver.delete(ContentUris.withAppendedId(Gambar.EXTERNAL_CONTENT_URI, cursor.getLong(0)),
                                    None, None)
            finally:
                cursor.close()
    except Exception:
        pass
    values = ContentValues()
    values.put(Columns.DISPLAY_NAME, name)
    values.put(Columns.MIME_TYPE, mime)
    values.put(Columns.RELATIVE_PATH, FOLDER_FOTO)
    uri = resolver.insert(Gambar.EXTERNAL_CONTENT_URI, values)
    if uri is None:
        raise OSError("Android menolak menyiapkan foto untuk dikirim.")
    out = resolver.openOutputStream(uri)
    try:
        out.write(data)
        out.flush()
    finally:
        out.close()
    return uri


# Salin teks ke papan klip; WhatsApp di sebagian HP membuang teks kalau ada foto, jadi teks bisa ditempel manual
def _salin_teks(text: str) -> bool:
    try:
        from jnius import autoclass, cast
        ClipData = autoclass("android.content.ClipData")
        Context = autoclass("android.content.Context")
        String = autoclass("java.lang.String")
        Char = "java.lang.CharSequence"
        klip = ClipData.newPlainText(cast(Char, String("Teks reimburse")), cast(Char, String(text)))
        _activity().getSystemService(Context.CLIPBOARD_SERVICE).setPrimaryClip(klip)
        return True
    except Exception as err:
        print("salin_teks:", err)
        return False


# Buka WhatsApp dengan foto dan teks; kalau tidak ada, tampilkan pilihan aplikasi bagikan
def _share_whatsapp(name: str, data: bytes, mime: str, text: str) -> str:
    from jnius import autoclass, cast
    if autoclass("android.os.Build$VERSION").SDK_INT < 29:
        raise OSError("Kirim ke WhatsApp butuh Android 10 atau lebih baru.")
    Intent = autoclass("android.content.Intent")
    uri = _uri_foto(name, data, mime)
    activity = _activity()
    _salin_teks(text)

    def buat():
        niat = Intent(Intent.ACTION_SEND)
        niat.setType(mime)
        niat.putExtra(Intent.EXTRA_STREAM, cast("android.os.Parcelable", uri))
        niat.putExtra(Intent.EXTRA_TEXT, text)
        niat.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        return niat

    return _buka_whatsapp(Intent, buat, activity)


# Coba WhatsApp biasa, lalu WhatsApp Business, lalu menu bagikan
def _buka_whatsapp(Intent, buat, activity) -> str:
    from jnius import autoclass, cast
    for paket in WHATSAPP_PAKET:
        niat = buat()
        niat.setPackage(paket)
        try:
            activity.startActivity(niat)
            return paket
        except Exception:
            continue
    String = autoclass("java.lang.String")
    activity.startActivity(Intent.createChooser(buat(), cast("java.lang.CharSequence", String("Kirim lewat"))))
    return "chooser"


# Keluar aplikasi
def exit_app(delay: float = 0.3) -> None:
    def work():
        time.sleep(delay)
        try:
            run_on_main(_finish, timeout=3.0)
        except Exception as err:
            print("exit_app:", err)
        time.sleep(0.4)
        os._exit(0)
    threading.Thread(target=work, daemon=True).start()


# Tutup activity
def _finish() -> None:
    _activity().finishAndRemoveTask()


# Cari WebView di tampilan
def _find_webview(view):
    from jnius import autoclass, cast
    Class = autoclass("java.lang.Class")
    if Class.forName("android.webkit.WebView").isInstance(view):
        return cast("android.webkit.WebView", view)
    if Class.forName("android.view.ViewGroup").isInstance(view):
        group = cast("android.view.ViewGroup", view)
        for i in range(group.getChildCount()):
            found = _find_webview(group.getChildAt(i))
            if found is not None:
                return found
    return None


# Rapikan WebView: riwayat dan fokus
def _tidy(webview) -> None:
    url = webview.getUrl() or ""
    if url.split("?")[0].split("#")[0].rstrip("/").endswith("/app") and webview.canGoBack():
        webview.clearHistory()
    if not webview.hasFocus():
        webview.requestFocus()


# Warna latar sesuai tema tersimpan
def latar_tema() -> str:
    return LATAR_WEBVIEW_TERANG if cfg.read_theme() == "light" else LATAR_WEBVIEW


# Terapkan latar WebView dan jendela sesuai tema (thread utama)
def _latar_tema(webview, paksa: bool = False) -> None:
    warna = latar_tema()
    if not paksa and _latar[0] == warna:
        return
    from jnius import autoclass
    nilai = autoclass("android.graphics.Color").parseColor(warna)
    webview.setBackgroundColor(nilai)
    _activity().getWindow().setBackgroundDrawable(autoclass("android.graphics.drawable.ColorDrawable")(nilai))
    _latar[0] = warna


# Runnable perapian WebView
def _tidy_runnable():
    global _tidy_job
    if _tidy_job is None:
        from jnius import PythonJavaClass, java_method

        class Tidy(PythonJavaClass):
            __javainterfaces__ = ["java/lang/Runnable"]
            __javacontext__ = "app"

            @java_method("()V")
            def run(self):
                try:
                    if _hooked is not None:
                        _tidy(_hooked)
                        _latar_tema(_hooked)
                except Exception as err:
                    print("tidy_webview:", err)

        _tidy_job = Tidy()
    return _tidy_job


# Pasang tombol kembali dan latar WebView
def _hook_once() -> bool:
    global _hooked
    from jnius import PythonJavaClass, java_method

    activity = _activity()
    webview = _find_webview(activity.getWindow().getDecorView())
    if webview is None:
        return False
    if _hooked is not None and _hooked.equals(webview):
        activity.runOnUiThread(_tidy_runnable())
        return True

    class BackListener(PythonJavaClass):
        __javainterfaces__ = ["android/view/View$OnKeyListener"]
        __javacontext__ = "app"

        @java_method("(Landroid/view/View;ILandroid/view/KeyEvent;)Z")
        def onKey(self, view, key_code, event):
            if key_code != KEYCODE_BACK:
                return False
            if event.getAction() == ACTION_UP:
                now = event.getEventTime()
                if now - _last_back[0] >= 200:
                    _last_back[0] = now
                    webview.evaluateJavascript("window.__back && window.__back()", None)
            return True

    class OnUi(PythonJavaClass):
        __javainterfaces__ = ["java/lang/Runnable"]
        __javacontext__ = "app"

        @java_method("()V")
        def run(self):
            try:
                _latar_tema(webview, paksa=True)
            except Exception as err:
                print("latar_webview:", err)
            listener = BackListener()
            _keep.append(listener)
            webview.setFocusableInTouchMode(True)
            webview.setOnKeyListener(listener)
            webview.requestFocus()

    task = OnUi()
    _keep.append(task)
    activity.runOnUiThread(task)
    _hooked = webview
    activity.runOnUiThread(_tidy_runnable())
    return True
