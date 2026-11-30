import base64
import http.client
import io
import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from jadwal import droid, reimburse, server
from jadwal import settings as cfg


# Foto uji dalam base64
def foto_b64(ukuran=(3000, 2000), mode="RGB", fmt="JPEG"):
    out = io.BytesIO()
    Image.new(mode, ukuran, "white").save(out, fmt)
    return base64.b64encode(out.getvalue()).decode()


def isian(**lebih):
    data = {"foto": foto_b64(), "tanggal": "2026-12-01", "nominal": "150.000", "nama": "Budi",
            "rekening": "1234567890", "bank": "BCA", "catatan": ""}
    data.update(lebih)
    return data


# Folder data sementara untuk setiap tes
class DataSementara(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(cfg, "DATA_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)


class RingkasanDanRiwayat(DataSementara):
    def test_teks_ringkas_hanya_tanggal_nominal_dan_catatan(self):
        item = reimburse.tambah(isian(nama="Icha", rekening="191125", bank="BCA", nominal="5.100.000", catatan="Samsung A56 8/256"))
        self.assertEqual(reimburse.pesan(item, ringkas=True),
                         "Catatan: Samsung A56 8/256\nTanggal: *1 Desember 2026*\nNominal: Rp 5.100.000")
        self.assertIn("Nama: *Icha*", reimburse.pesan(item))            # tanpa ringkas tetap lengkap
        self.assertIn("Rekening: 191125 *BCA*", reimburse.pesan(item))

    def test_ringkasan_total_rekening_dan_nama(self):
        a = reimburse.tambah(isian(nama="Icha", rekening="191125", bank="BCA", nominal="5.100.000"))
        b = reimburse.tambah(isian(nama="Icha", rekening="191125", bank="BCA", nominal="900.000"))
        self.assertEqual(reimburse.pesan_ringkasan([a, b]), "Nama: *Icha*\nRekening: 191125 *BCA*\nTotal: Rp 6.000.000")
        with self.assertRaises(reimburse.ReimburseError):
            reimburse.pesan_ringkasan([])

    def test_ringkasan_memakai_rekening_yang_terisi_walau_reimburse_pertama_kosong(self):
        a = reimburse.tambah(isian(nama="Whiz", rekening="", bank="", nominal="1.000"))
        b = reimburse.tambah(isian(nama="Whiz", rekening="111", bank="BCA", nominal="2.000"))
        self.assertEqual(reimburse.pesan_ringkasan([a, b]), "Nama: *Whiz*\nRekening: 111 *BCA*\nTotal: Rp 3.000")

    def test_foto_terakhir_tetap_ringkas_dan_total_terpisah(self):
        a = reimburse.tambah(isian(nama="Whiz", rekening="111", bank="BCA", nominal="1.000"))
        b = reimburse.tambah(isian(nama="Whiz", rekening="111", bank="BCA", nominal="2.000", catatan="gas"))
        self.assertEqual(reimburse.pesan(b, ringkas=True), "Catatan: gas\nTanggal: *1 Desember 2026*\nNominal: Rp 2.000")
        self.assertEqual(reimburse.pesan_ringkasan([a, b]), "Nama: *Whiz*\nRekening: 111 *BCA*\nTotal: Rp 3.000")

    def test_dana_lama_dan_baru_ditulis_huruf_besar(self):
        a = reimburse.tambah(isian(nama="Rina", rekening="5", bank="Dana"))
        self.assertEqual(a["bank"], "DANA")
        data = reimburse._muat()
        data[0]["bank"] = "Dana"                                                              # seperti data lama
        reimburse._simpan(data)
        reimburse._tulis_json(reimburse.berkas_nama(), [{"nama": "Rina", "rekening": "5", "bank": "Dana"}])
        self.assertEqual(reimburse.daftar()[0]["bank"], "DANA")
        self.assertEqual(reimburse.riwayat()[0]["bank"], "DANA")
        self.assertIn("Rekening: 5 *DANA*", reimburse.pesan(reimburse.cari(a["id"])))

    def test_riwayat_satu_baris_per_nama_terbaru_di_depan_dan_tetap_ada_setelah_dihapus(self):
        reimburse.tambah(isian(nama="Whiz", rekening="111", bank="BCA"))
        reimburse.tambah(isian(nama="Prime", rekening="222", bank="BRI"))
        reimburse.tambah(isian(nama="whiz ", rekening="111", bank="bca"))                  # sama, beda huruf/spasi
        reimburse.tambah(isian(nama="Whiz", rekening="999", bank="BCA"))                    # rekening lain: tetap satu baris
        self.assertEqual(reimburse.riwayat(), [{"nama": "Whiz", "rekening": "999", "bank": "BCA"},
                                               {"nama": "Prime", "rekening": "222", "bank": "BRI"}])
        for x in reimburse.daftar():
            reimburse.hapus(x["id"])
        self.assertEqual(len(reimburse.riwayat()), 2)                                        # riwayat tidak ikut terhapus
        self.assertEqual(reimburse.daftar(), [])

    def test_nama_tanpa_rekening_tidak_menghapus_rekening_yang_sudah_tercatat(self):
        reimburse.tambah(isian(nama="Whiz", rekening="111", bank="BCA"))
        reimburse.tambah(isian(nama="Whiz", rekening="", bank=""))
        self.assertEqual(reimburse.riwayat(), [{"nama": "Whiz", "rekening": "111", "bank": "BCA"}])

    def test_riwayat_lama_yang_dobel_digabung_saat_dibaca(self):
        reimburse.tambah(isian(nama="Whiz", rekening="111", bank="BCA"))
        reimburse._tulis_json(reimburse.berkas_nama(), [{"nama": "Whiz", "rekening": "999", "bank": "BCA"},
                                                        {"nama": "WHIZ", "rekening": "111", "bank": "BCA"}])
        self.assertEqual(reimburse.riwayat(), [{"nama": "Whiz", "rekening": "999", "bank": "BCA"}])

    def test_riwayat_awal_dari_reimburse_lama_dan_nama_kosong_tidak_dicatat(self):
        reimburse.tambah(isian(nama="Rina", rekening="5", bank="DANA"))
        reimburse.tambah(isian(nama="", rekening="", bank=""))
        reimburse.berkas_nama().unlink()                                                     # seperti data sebelum fitur ini
        self.assertEqual([x["nama"] for x in reimburse.riwayat()], ["Rina"])
        self.assertTrue(reimburse.berkas_nama().exists())

    def test_ubah_nama_mencatat_nama_baru(self):
        a = reimburse.tambah(isian(nama="Budi"))
        reimburse.ubah(a["id"], isian(foto=None, nama="Budiman"))
        self.assertEqual([x["nama"] for x in reimburse.riwayat()], ["Budiman", "Budi"])


class IsianDanPesan(DataSementara):
    def test_teks_whatsapp_sesuai_format(self):
        item = reimburse.tambah(isian(catatan=""))
        self.assertEqual(reimburse.pesan(item), "Tanggal: *1 Desember 2026*\nNominal: Rp 150.000\n"
                                                "Nama: *Budi*\nRekening: 1234567890 *BCA*")

    def test_baris_kosong_dilewati_dan_catatan_ditambah_kalau_ada(self):
        item = reimburse.tambah(isian(nama="", rekening="", bank="", catatan="Beli gas"))
        self.assertEqual(reimburse.pesan(item), "Catatan: Beli gas\nTanggal: *1 Desember 2026*\nNominal: Rp 150.000")

    def test_bank_tanpa_nomor_dan_nomor_tanpa_bank(self):
        self.assertIn("Rekening: *DANA*", reimburse.pesan(reimburse.tambah(isian(rekening="", bank="DANA"))))
        self.assertIn("Rekening: 123", reimburse.pesan(reimburse.tambah(isian(rekening="123", bank=""))))

    def test_tanda_tebal_dan_baris_baru_dibersihkan_dari_nama(self):
        item = reimburse.tambah(isian(nama="Bu *Ani*\nRina", bank="Ban*k"))
        self.assertEqual(item["nama"], "Bu Ani Rina")
        self.assertEqual(item["bank"], "Bank")

    def test_nominal_dengan_titik_dan_batas(self):
        self.assertEqual(reimburse.tambah(isian(nominal="1.250.000"))["nominal"], 1250000)
        for salah in ("", "abc", "0", "-5", "1" * 15):
            with self.assertRaises(reimburse.ReimburseError, msg=salah):
                reimburse.tambah(isian(nominal=salah))

    def test_tanggal_tidak_valid_ditolak(self):
        for salah in ("", "01-12-2026", "2026-13-40"):
            with self.assertRaises(reimburse.ReimburseError):
                reimburse.tambah(isian(tanggal=salah))

    def test_nomor_rekening_hanya_angka(self):
        self.assertEqual(reimburse.tambah(isian(rekening="12-34 ab#56"))["rekening"], "12-34 56")

    def test_rupiah_dan_tanggal(self):
        self.assertEqual(reimburse.rupiah(1000000), "Rp 1.000.000")
        self.assertEqual(reimburse.rupiah(500), "Rp 500")
        self.assertEqual(reimburse.tanggal_id("2026-02-09"), "9 Februari 2026")


class FotoNota(DataSementara):
    def test_foto_besar_dikecilkan_jadi_jpeg(self):
        item = reimburse.tambah(isian())
        gambar = Image.open(io.BytesIO(reimburse.foto(item["id"])))
        self.assertEqual(gambar.format, "JPEG")
        self.assertLessEqual(max(gambar.size), reimburse.MAX_SISI_FOTO)

    def test_png_transparan_dan_data_url_diterima(self):
        data_url = "data:image/png;base64," + foto_b64((50, 40), "RGBA", "PNG")
        item = reimburse.tambah(isian(foto=data_url))
        self.assertEqual(Image.open(io.BytesIO(reimburse.foto(item["id"]))).format, "JPEG")

    def test_foto_wajib_dan_harus_gambar(self):
        for salah in (None, "", "bukan gambar", base64.b64encode(b"teks biasa").decode()):
            with self.assertRaises(reimburse.ReimburseError):
                reimburse.tambah(isian(foto=salah))
        self.assertEqual(reimburse.daftar(), [])

    def test_id_aneh_ditolak(self):
        for salah in ("../state", "a/b", "", "x" * 41):
            with self.assertRaises(reimburse.ReimburseError):
                reimburse.berkas_foto(salah)


def gambar_b64(mode, fmt, ukuran=(64, 48)):
    out = io.BytesIO()
    Image.new(mode, ukuran).save(out, fmt)
    return base64.b64encode(out.getvalue()).decode()


HEIC_PALSU = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64       # Pillow tidak mengenalinya


class FormatFoto(DataSementara):
    def test_semua_format_umum_diubah_jadi_jpeg(self):
        from PIL import features
        kasus = [("RGB", "JPEG"), ("CMYK", "JPEG"), ("L", "JPEG"), ("RGBA", "PNG"), ("P", "PNG"), ("LA", "PNG"),
                 ("I;16", "PNG"), ("RGB", "WEBP"), ("P", "GIF"), ("RGB", "BMP"), ("RGB", "TIFF"), ("I;16", "TIFF"),
                 ("RGBA", "ICO"), ("RGB", "PPM")]
        for mode, fmt in kasus:
            with self.subTest(fmt=fmt, mode=mode):
                if fmt == "WEBP" and not features.check("webp"):
                    self.skipTest("Pillow tanpa WebP")
                item = reimburse.tambah(isian(foto=gambar_b64(mode, fmt)))
                self.assertEqual(Image.open(io.BytesIO(reimburse.foto(item["id"]))).format, "JPEG")

    def test_jpeg_tidak_memanggil_dekoder_android(self):
        with mock.patch.object(droid, "ON_ANDROID", True), mock.patch.object(droid, "decode_gambar") as dec:
            reimburse.tambah(isian())
        dec.assert_not_called()

    def test_format_asing_dialihkan_ke_dekoder_android(self):
        jpeg = base64.b64decode(foto_b64((40, 30)))
        with mock.patch.object(droid, "ON_ANDROID", True), \
                mock.patch.object(droid, "decode_gambar", return_value=jpeg) as dec:
            item = reimburse.tambah(isian(foto=base64.b64encode(HEIC_PALSU).decode()))
        self.assertEqual(dec.call_args[0][0], HEIC_PALSU)
        self.assertEqual(Image.open(io.BytesIO(reimburse.foto(item["id"]))).format, "JPEG")

    def test_format_asing_ditolak_kalau_android_gagal_atau_bukan_android(self):
        kirim = isian(foto=base64.b64encode(HEIC_PALSU).decode())
        with mock.patch.object(droid, "ON_ANDROID", True), \
                mock.patch.object(droid, "decode_gambar", side_effect=OSError("gagal")):
            with self.assertRaises(reimburse.ReimburseError) as ctx:
                reimburse.tambah(kirim)
        self.assertEqual(ctx.exception.status, 422)
        self.assertNotIn("JPG atau PNG", ctx.exception.message)
        with mock.patch.object(droid, "ON_ANDROID", False), self.assertRaises(reimburse.ReimburseError):
            reimburse.tambah(kirim)
        self.assertEqual(reimburse.daftar(), [])


# Kelas Java palsu untuk menguji decode_gambar tanpa perangkat
class FakeBerkas:
    def __init__(self, jalur):
        self.jalur = jalur


class FakeAliran:
    def __init__(self, jalur):
        self.fh = open(jalur, "wb")

    def flush(self): self.fh.flush()
    def close(self): self.fh.close()


class FakeBitmap:
    def __init__(self, isi): self.isi = isi

    def compress(self, format_, mutu, aliran):
        aliran.fh.write(self.isi)
        return True


class DekoderAndroid(unittest.TestCase):
    def jalankan(self, sdk=33, data=b"HEIC-ASLI"):
        catatan = {}
        keluar = base64.b64decode(foto_b64((20, 10)))

        class FakeDecoder:
            @staticmethod
            def createSource(berkas):
                catatan["masuk"] = berkas.jalur
                catatan["isi_masuk"] = Path(berkas.jalur).read_bytes()
                return berkas

            @staticmethod
            def decodeBitmap(sumber):
                return FakeBitmap(keluar)

        kelas = {"android.os.Build$VERSION": types.SimpleNamespace(SDK_INT=sdk), "android.graphics.ImageDecoder": FakeDecoder,
                 "java.io.File": FakeBerkas, "java.io.FileOutputStream": FakeAliran,
                 "android.graphics.Bitmap$CompressFormat": types.SimpleNamespace(JPEG="JPEG")}
        jnius = types.SimpleNamespace(autoclass=lambda nama: kelas[nama])
        with mock.patch.dict(sys.modules, {"jnius": jnius}):
            return droid.decode_gambar(data), catatan, keluar

    def test_mengubah_lewat_dekoder_bawaan_android_dan_membersihkan_berkas_sementara(self):
        hasil, catatan, keluar = self.jalankan()
        self.assertEqual(hasil, keluar)
        self.assertEqual(catatan["isi_masuk"], b"HEIC-ASLI")
        self.assertFalse(Path(catatan["masuk"]).exists())

    def test_android_lama_ditolak(self):
        with self.assertRaises(OSError):
            self.jalankan(sdk=27)


class DaftarReimburse(DataSementara):
    def test_tambah_ubah_tandai_hapus(self):
        a = reimburse.tambah(isian())
        self.assertFalse(a["terkirim"])
        b = reimburse.ubah(a["id"], isian(foto=None, nominal="99000", nama="Rina"))
        self.assertEqual((b["nominal"], b["nama"]), (99000, "Rina"))
        self.assertTrue(reimburse.foto(a["id"]))                      # foto lama tetap kalau tidak diganti
        c = reimburse.tandai(a["id"], True)
        self.assertTrue(c["terkirim"] and c["waktu_kirim"])
        d = reimburse.tandai(a["id"], False)
        self.assertFalse(d["terkirim"] or d["waktu_kirim"])
        reimburse.hapus(a["id"])
        self.assertEqual(reimburse.daftar(), [])
        self.assertFalse(list((cfg.DATA_DIR / "reimburse" / "foto").glob("*.jpg")))

    def test_id_tidak_ada(self):
        for fungsi in (lambda: reimburse.ubah("nope", isian()), lambda: reimburse.tandai("nope", True),
                       lambda: reimburse.hapus("nope"), lambda: reimburse.foto("nope")):
            with self.assertRaises(reimburse.ReimburseError) as ctx:
                fungsi()
            self.assertEqual(ctx.exception.status, 404)

    def test_berkas_rusak_tidak_menjatuhkan_daftar(self):
        (cfg.DATA_DIR / "reimburse").mkdir(parents=True)
        reimburse.berkas_daftar().write_text("{rusak", encoding="utf-8")
        self.assertEqual(reimburse.daftar(), [])
        self.assertEqual(reimburse.daftar(), [])
        reimburse.tambah(isian())
        self.assertEqual(len(reimburse.daftar()), 1)

    def test_data_tersimpan_antar_pemuatan(self):
        a = reimburse.tambah(isian())
        self.assertEqual([x["id"] for x in reimburse.daftar()], [a["id"]])


# Server HTTP sungguhan di port acak
class RuteReimburse(DataSementara):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server("127.0.0.1", 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def minta(self, metode, jalur, isi=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        corak = json.dumps(isi).encode() if isi is not None else None
        conn.request(metode, jalur, body=corak, headers={"Content-Type": "application/json"} if corak else {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, resp.getheader("Content-Type"), data

    def test_alur_lengkap_lewat_http(self):
        status, _, data = self.minta("POST", "/api/reimburse", isian())
        self.assertEqual(status, 201)
        item = json.loads(data)
        status, _, data = self.minta("GET", "/api/reimburse")
        self.assertEqual([x["id"] for x in json.loads(data)["items"]], [item["id"]])
        status, tipe, data = self.minta("GET", f"/api/reimburse/{item['id']}/foto")
        self.assertEqual((status, tipe), (200, "image/jpeg"))
        self.assertTrue(data.startswith(b"\xff\xd8"))
        status, _, data = self.minta("PUT", f"/api/reimburse/{item['id']}", isian(foto=None, nominal="5000"))
        self.assertEqual(json.loads(data)["nominal"], 5000)
        status, _, data = self.minta("POST", f"/api/reimburse/{item['id']}/status", {"terkirim": True})
        self.assertTrue(json.loads(data)["terkirim"])
        status, _, _ = self.minta("POST", f"/api/reimburse/{item['id']}/hapus")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(self.minta("GET", "/api/reimburse")[2])["items"], [])

    def test_kirim_di_luar_android_mengembalikan_teks(self):
        item = json.loads(self.minta("POST", "/api/reimburse", isian())[2])
        status, _, data = self.minta("POST", f"/api/reimburse/{item['id']}/kirim")
        hasil = json.loads(data)
        self.assertEqual(status, 200)
        self.assertFalse(hasil["shared"])
        self.assertTrue(hasil["text"].startswith("Tanggal: *1 Desember 2026*"))

    def test_kirim_di_android_memanggil_share_dengan_foto_dan_teks(self):
        item = json.loads(self.minta("POST", "/api/reimburse", isian())[2])
        with mock.patch.object(droid, "ON_ANDROID", True), \
                mock.patch.object(droid, "share_whatsapp", return_value="com.whatsapp") as share:
            status, _, data = self.minta("POST", f"/api/reimburse/{item['id']}/kirim")
        self.assertEqual((status, json.loads(data)["app"]), (200, "com.whatsapp"))
        nama, foto, mime, teks = share.call_args[0]
        self.assertEqual((nama, mime), (f"reimburse_{item['id']}.jpg", "image/jpeg"))
        self.assertTrue(foto.startswith(b"\xff\xd8"))
        self.assertIn("Nominal: Rp 150.000", teks)

    def test_kirim_mode_ringkas_dan_riwayat_ikut_di_daftar(self):
        item = json.loads(self.minta("POST", "/api/reimburse", isian(catatan="gas"))[2])
        hasil = json.loads(self.minta("POST", f"/api/reimburse/{item['id']}/kirim", {"ringkas": True})[2])
        self.assertEqual(hasil["text"], "Catatan: gas\nTanggal: *1 Desember 2026*\nNominal: Rp 150.000")
        penuh = json.loads(self.minta("POST", f"/api/reimburse/{item['id']}/kirim", {"ringkas": "ya"})[2])["text"]
        self.assertIn("Nama: *Budi*", penuh)                                                   # hanya true yang meringkas
        daftar = json.loads(self.minta("GET", "/api/reimburse")[2])
        self.assertEqual(daftar["riwayat"], [{"nama": "Budi", "rekening": "1234567890", "bank": "BCA"}])

    def test_total_dikirim_terpisah_dan_disalin(self):
        a = json.loads(self.minta("POST", "/api/reimburse", isian(nominal="5.100.000"))[2])
        b = json.loads(self.minta("POST", "/api/reimburse", isian(nominal="900.000", catatan="gas"))[2])
        foto = json.loads(self.minta("POST", f"/api/reimburse/{b['id']}/kirim", {"ringkas": True})[2])["text"]
        self.assertNotIn("Total:", foto)
        isi = {"ids": [a["id"], b["id"], a["id"]]}
        total = "Nama: *Budi*\nRekening: 1234567890 *BCA*\nTotal: Rp 6.000.000"
        self.assertEqual(json.loads(self.minta("POST", "/api/reimburse/total", isi)[2])["text"], total)
        with mock.patch.object(droid, "ON_ANDROID", True), \
                mock.patch.object(droid, "share_whatsapp_teks", return_value="com.whatsapp") as share:
            status = self.minta("POST", "/api/reimburse/total", isi)[0]
        self.assertEqual((status, share.call_args[0]), (200, (total,)))

    def test_total_tidak_valid_ditolak(self):
        for isi in ({}, {"ids": []}, {"ids": "x"}, {"ids": [1]}):
            self.assertEqual(self.minta("POST", "/api/reimburse/total", isi)[0], 400, isi)
        self.assertEqual(self.minta("POST", "/api/reimburse/total", {"ids": ["nope"]})[0], 404)

    def test_galat_share_jadi_pesan_jelas(self):
        item = json.loads(self.minta("POST", "/api/reimburse", isian())[2])
        with mock.patch.object(droid, "ON_ANDROID", True), \
                mock.patch.object(droid, "share_whatsapp", side_effect=OSError("tidak ada")):
            status, _, data = self.minta("POST", f"/api/reimburse/{item['id']}/kirim")
        self.assertEqual(status, 500)
        self.assertIn("WhatsApp tidak bisa dibuka", json.loads(data)["error"])

    def test_galat_umum(self):
        self.assertEqual(self.minta("POST", "/api/reimburse", {"tanggal": "x"})[0], 422)
        self.assertEqual(self.minta("POST", "/api/reimburse", None)[0], 400)
        self.assertEqual(self.minta("GET", "/api/reimburse/nope/foto")[0], 404)
        self.assertEqual(self.minta("DELETE", "/api/reimburse")[0], 501)
        self.assertEqual(self.minta("PUT", "/api/reimburse")[0], 405)
        self.assertEqual(self.minta("POST", "/api/reimburse/abc/status", {"terkirim": "ya"})[0], 400)
        self.assertEqual(self.minta("GET", "/api/reimburse/..%2Fstate/foto")[0], 404)


# jnius palsu untuk menguji urutan paket WhatsApp tanpa perangkat
class FakeNiat:
    dibuat = []

    def __init__(self, aksi=None):
        self.paket, self.extra = None, {}
        FakeNiat.dibuat.append(self)

    def setType(self, t): self.tipe = t
    def putExtra(self, k, v): self.extra[k] = v
    def addFlags(self, f): pass
    def setPackage(self, p): self.paket = p


class FakeIntent(FakeNiat):
    ACTION_SEND, EXTRA_STREAM, EXTRA_TEXT, FLAG_GRANT_READ_URI_PERMISSION = "SEND", "STREAM", "TEXT", 1

    @staticmethod
    def createChooser(niat, judul):
        niat.chooser = True
        return niat


class FakeActivity:
    def __init__(self, tersedia):
        self.tersedia, self.dibuka = tersedia, []

    def startActivity(self, niat):
        if getattr(niat, "chooser", False) or niat.paket in self.tersedia:
            self.dibuka.append(niat)
            return
        raise RuntimeError("ActivityNotFoundException")


class ShareWhatsapp(unittest.TestCase):
    def jalankan(self, tersedia):
        FakeNiat.dibuat.clear()
        aktivitas = FakeActivity(tersedia)
        kelas = {"android.content.Intent": FakeIntent, "android.os.Build$VERSION": types.SimpleNamespace(SDK_INT=33),
                 "java.lang.String": lambda x: x}
        jnius = types.SimpleNamespace(autoclass=lambda nama: kelas[nama], cast=lambda t, o: o)
        with mock.patch.dict(sys.modules, {"jnius": jnius}), \
                mock.patch.object(droid, "_activity", return_value=aktivitas), \
                mock.patch.object(droid, "_uri_foto", return_value="content://foto/1"):
            hasil = droid._share_whatsapp("n.jpg", b"x", "image/jpeg", "halo")
        return hasil, aktivitas

    def test_whatsapp_biasa_dicoba_dulu(self):
        hasil, akt = self.jalankan({"com.whatsapp", "com.whatsapp.w4b"})
        self.assertEqual(hasil, "com.whatsapp")
        niat = akt.dibuka[0]
        self.assertEqual((niat.extra["STREAM"], niat.extra["TEXT"], niat.tipe), ("content://foto/1", "halo", "image/jpeg"))

    def test_teks_disalin_ke_papan_klip_dan_kegagalannya_tidak_menghalangi_kirim(self):
        klip = []

        class FakeClipData:
            @staticmethod
            def newPlainText(label, isi): return (label, isi)

        class FakeManager:
            def setPrimaryClip(self, c): klip.append(c)

        akt = types.SimpleNamespace(getSystemService=lambda nama: FakeManager())
        kelas = {"android.content.ClipData": FakeClipData,
                 "android.content.Context": types.SimpleNamespace(CLIPBOARD_SERVICE="clipboard"),
                 "java.lang.String": lambda x: x}
        jnius = types.SimpleNamespace(autoclass=lambda nama: kelas[nama], cast=lambda t, o: o)
        with mock.patch.dict(sys.modules, {"jnius": jnius}), mock.patch.object(droid, "_activity", return_value=akt):
            self.assertTrue(droid._salin_teks("halo"))
        self.assertEqual(klip, [("Teks reimburse", "halo")])
        with mock.patch.dict(sys.modules, {"jnius": types.SimpleNamespace(autoclass=lambda nama: 1 / 0, cast=None)}):
            self.assertFalse(droid._salin_teks("halo"))
        self.assertEqual(self.jalankan({"com.whatsapp"})[0], "com.whatsapp")

    def test_pindah_ke_whatsapp_business_lalu_menu_bagikan(self):
        self.assertEqual(self.jalankan({"com.whatsapp.w4b"})[0], "com.whatsapp.w4b")
        hasil, akt = self.jalankan(set())
        self.assertEqual(hasil, "chooser")
        self.assertTrue(akt.dibuka[0].chooser)

    def _jalankan_total(self, tersedia, teks="Nama: *Budi*\nTotal: Rp 150.000"):
        FakeNiat.dibuat.clear()
        aktivitas = FakeActivity(tersedia)

        class FakeNiatLink(FakeIntent):
            ACTION_VIEW = "VIEW"

            def setData(self, uri): self.data = uri

        class FakeUri:
            @staticmethod
            def parse(s): return s

        kelas = {"android.content.Intent": FakeNiatLink, "android.net.Uri": FakeUri, "java.lang.String": lambda x: x}
        jnius = types.SimpleNamespace(autoclass=lambda nama: kelas[nama], cast=lambda t, o: o)
        with mock.patch.dict(sys.modules, {"jnius": jnius}), \
                mock.patch.object(droid, "_activity", return_value=aktivitas), \
                mock.patch.object(droid, "_salin_teks") as salin:
            hasil = droid._share_teks(teks)
        salin.assert_called_once_with(teks)
        return hasil, aktivitas

    def test_total_dibuka_lewat_tautan_whatsapp_dengan_teks_di_tautan_dan_disalin(self):
        teks = "Nama: *Budi*\nTotal: Rp 150.000"
        hasil, akt = self._jalankan_total({"com.whatsapp"}, teks)
        self.assertEqual(hasil, "com.whatsapp")
        niat = akt.dibuka[0]
        self.assertEqual((niat.paket, niat.data),
                         ("com.whatsapp", "whatsapp://send?text=Nama%3A%20%2ABudi%2A%0ATotal%3A%20Rp%20150.000"))
        self.assertEqual(niat.extra, {})                 # teks tidak lewat extra Intent: WhatsApp tidak bisa menerimanya kosong

    def test_total_pindah_ke_whatsapp_business_lalu_menu_bagikan(self):
        self.assertEqual(self._jalankan_total({"com.whatsapp.w4b"})[0], "com.whatsapp.w4b")
        hasil, akt = self._jalankan_total(set())
        self.assertEqual(hasil, "chooser")
        niat = akt.dibuka[0]
        self.assertEqual((niat.tipe, niat.extra), ("text/plain", {"TEXT": "Nama: *Budi*\nTotal: Rp 150.000"}))

    def test_android_lama_ditolak(self):
        kelas = {"android.os.Build$VERSION": types.SimpleNamespace(SDK_INT=28)}
        jnius = types.SimpleNamespace(autoclass=lambda nama: kelas[nama], cast=lambda t, o: o)
        with mock.patch.dict(sys.modules, {"jnius": jnius}), self.assertRaises(OSError):
            droid._share_whatsapp("n.jpg", b"x", "image/jpeg", "halo")

    def test_dititipkan_ke_thread_utama(self):
        with mock.patch.object(droid, "run_on_main", return_value="com.whatsapp") as rm:
            self.assertEqual(droid.share_whatsapp("n.jpg", b"x", "image/jpeg", "halo"), "com.whatsapp")
        self.assertIs(rm.call_args[0][0], droid._share_whatsapp)


class HalamanReimburse(unittest.TestCase):
    def test_halaman_dan_pemilih_foto_terpasang(self):
        html = (cfg.WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("reimburse(){return rbView()}", html)
        self.assertIn("['reimburse','rcp','Reimburse']", html)
        self.assertIn('accept="image/*"', html)
        self.assertTrue("window.open" not in html)      # open() di halaman adalah popup bawah milik aplikasi

    def test_tab_terkirim_punya_hapus_per_kartu_dan_hapus_semua(self):
        html = (cfg.WEB_DIR / "index.html").read_text(encoding="utf-8")
        for harus in ("function rbDelAllAsk(", "async function rbDelAll(", "Hapus dari daftar", "cur.map(x=>rbCard(x,sent))"):
            self.assertIn(harus, html)

    def test_antrian_per_nama_langkah_total_dan_dropdown_nama_ada_di_halaman(self):
        html = (cfg.WEB_DIR / "index.html").read_text(encoding="utf-8")
        for harus in ("const rbKey=", "if(m)steps.push({total:true,g:k})", "'/api/reimburse/total',{ids}", "ringkas:!!s.ringkas",
                      "function rbPilihNama(", "const rbSaranHtml=", 'oninput="rbSaran()"', 'class="rbd" id="rbd"', "RB.riw=d.riwayat"):
            self.assertIn(harus, html)
        self.assertIn("steps:[{id,g:'',ringkas:false}]", html)               # kirim satu: teks lengkap tanpa total
        self.assertNotIn("/api/reimburse/ringkasan", html)
        self.assertNotIn("\n.rbs", html)                                      # .rbs milik tombol bank (.btn.rbs), jangan dipakai ulang

    def test_layar_kirim_tanpa_teks_petunjuk(self):
        html = (cfg.WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("pilih chat tujuan", html)
        self.assertNotIn("Tempel", html)

    def test_pemilih_foto_menerima_semua_format(self):
        html = (cfg.WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('accept="image/*"', html)
        self.assertIn("function rbRaw(", html)                  # cadangan: kirim file asli kalau WebView tidak bisa membukanya
        self.assertTrue("JPG atau PNG" not in html)

    def test_nav_bawah_tiga_tab_dan_jadwal_global_di_menu_home(self):
        html = (cfg.WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("[['home','sum','Ringkasan'],['config','home','Home'],['reimburse','rcp','Reimburse']]", html)
        self.assertIn("['admin','usr','Admin'],['global','cal','Jadwal'],['print','prn','Print']", html)
        self.assertIn("else if(S.tab=='global')b=xv('gl','g');", html)
        self.assertNotIn("go('global')", html)
        self.assertNotIn("global(){return", html)

    def test_daftar_bank_tiga_kategori_dan_teks(self):
        html = (cfg.WEB_DIR / "index.html").read_text(encoding="utf-8")
        for baris in ("['Bank Nasional','BCA,BRI,BNI,MANDIRI,CIMB Niaga']", "['E-Wallet','Gopay,OVO,DANA,DOKU,LinkAja']",
                      "['Bank Digital','Jago,SeaBank,Allo Bank,blu by BCA Digital']"):
            self.assertIn(baris, html)
        self.assertIn('<h3 class="pt">Rekening bank</h3>', html)
        self.assertIn("'TIDAK ADA DATA.'", html)
        self.assertNotIn("Tekan TAMBAH", html)

    def test_pemilih_file_android_menerima_foto(self):
        spec = importlib_hook()
        self.assertIn("setTipe(__p.getAcceptTypes())", spec.FILE_JAVA)
        self.assertIn('startsWith("image/")', spec.FILE_PICK_ACTIVITY)
        self.assertIn("pick.setType(sTipe)", spec.FILE_PICK_ACTIVITY)


def importlib_hook():
    import importlib.util
    spec = importlib.util.spec_from_file_location("hook_p4a", Path(__file__).resolve().parent.parent / "p4a" / "hook.py")
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


if __name__ == "__main__":
    unittest.main()
