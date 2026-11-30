from __future__ import annotations

import base64
import binascii
import io
import json
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import date, datetime
from pathlib import Path

from . import droid
from . import settings as cfg

# Batas isian dan ukuran foto
MAX_NOMINAL = 999_999_999_999
MAX_SISI_FOTO = 1600
MUTU_FOTO = 85
MAX_RIWAYAT_NAMA = 300
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
KUNCI_TEKS = {"nama": 60, "rekening": 30, "bank": 40, "catatan": 300}
_kunci = threading.RLock()


# Galat isian reimburse (pesan ditampilkan ke pengguna)
class ReimburseError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# Lokasi data reimburse
def folder() -> Path:
    return cfg.DATA_DIR / "reimburse"


def berkas_daftar() -> Path:
    return folder() / "reimburse.json"


def berkas_nama() -> Path:
    return folder() / "nama.json"


# Penulisan baku nama bank; data lama yang tersimpan sebagai "Dana" ikut menjadi "DANA"
def baku_bank(bank) -> str:
    bank = str(bank or "")
    return "DANA" if bank.casefold() == "dana" else bank


def berkas_foto(item_id: str) -> Path:
    if not ID_RE.match(item_id):
        raise ReimburseError(404, "Reimburse tidak ditemukan.")
    return folder() / "foto" / f"{item_id}.jpg"


# Baca dan tulis daftar (tulis lewat berkas sementara supaya tidak rusak)
def _muat() -> list[dict]:
    try:
        data = json.loads(berkas_daftar().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    hasil = [x for x in data if isinstance(x, dict) and ID_RE.match(str(x.get("id", "")))]
    for x in hasil:
        if x.get("bank"):
            x["bank"] = baku_bank(x["bank"])
    return hasil


def _tulis_json(jalur: Path, data) -> None:
    folder().mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder(), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, jalur)


def _simpan(daftar: list[dict]) -> None:
    _tulis_json(berkas_daftar(), daftar)


# Riwayat nama: disimpan terpisah supaya tetap ada walau reimburse-nya dihapus
def _kunci_nama(nama: str) -> str:
    return re.sub(r"\s+", " ", nama.strip()).casefold()


def _muat_nama() -> list[dict] | None:
    try:
        data = json.loads(berkas_nama().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return [x for x in data if isinstance(x, dict) and x.get("nama")] if isinstance(data, list) else None


# Satu baris per nama (urutan terbaru di depan); rekening dan bank dari catatan terbaru yang terisi
def _gabung_nama(urut: list[dict]) -> list[dict]:
    hasil: dict[str, dict] = {}
    for x in urut:
        rek, bank = str(x.get("rekening", "")), baku_bank(x.get("bank", ""))
        ada = hasil.get(_kunci_nama(x["nama"]))
        if ada is None:
            hasil[_kunci_nama(x["nama"])] = {"nama": x["nama"], "rekening": rek, "bank": bank}
        elif not (ada["rekening"] or ada["bank"]) and (rek or bank):
            ada["rekening"], ada["bank"] = rek, bank
    return list(hasil.values())


# Riwayat awal dari reimburse yang sudah ada
def _turunkan_nama(semua: list[dict]) -> list[dict]:
    return _gabung_nama(sorted((x for x in semua if x.get("nama")), key=lambda i: str(i.get("dibuat", "")), reverse=True))


def _catat_nama(item: dict, semua: list[dict]) -> None:
    if not item.get("nama"):
        return
    riwayat = _muat_nama()
    if riwayat is None:
        riwayat = _turunkan_nama(semua)
    _tulis_json(berkas_nama(), _gabung_nama([item] + riwayat)[:MAX_RIWAYAT_NAMA])


# Nama yang pernah dipakai, terbaru di depan
def riwayat() -> list[dict]:
    with _kunci:
        data = _muat_nama()
        if data is None:
            data = _turunkan_nama(_muat())
            if data:
                _tulis_json(berkas_nama(), data)
        return _gabung_nama(data)


# Bersihkan teks: tanpa baris baru dan tanpa tanda tebal WhatsApp (*)
def bersih(teks, batas: int, satu_baris: bool = True) -> str:
    teks = "" if teks is None else str(teks)
    teks = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", teks)
    if satu_baris:
        teks = re.sub(r"\s+", " ", teks).replace("*", "")
    return teks.strip()[:batas]


# Periksa isian form; foto dicek terpisah
def periksa(data, baru: bool) -> dict:
    if not isinstance(data, dict):
        raise ReimburseError(400, "Permintaan tidak valid.")
    try:
        tanggal = date.fromisoformat(str(data.get("tanggal", "")))
    except ValueError:
        raise ReimburseError(422, "Tanggal tidak valid.")
    try:
        nominal = int(str(data.get("nominal", "")).replace(".", "").replace(",", "").strip())
    except ValueError:
        raise ReimburseError(422, "Nominal harus berupa angka.")
    if not 0 < nominal <= MAX_NOMINAL:
        raise ReimburseError(422, "Nominal harus lebih dari 0.")
    rekening = re.sub(r"[^0-9 \-]", "", bersih(data.get("rekening"), 60))[: KUNCI_TEKS["rekening"]].strip()
    return {
        "tanggal": tanggal.isoformat(),
        "nominal": nominal,
        "nama": bersih(data.get("nama"), KUNCI_TEKS["nama"]),
        "rekening": rekening,
        "bank": baku_bank(bersih(data.get("bank"), KUNCI_TEKS["bank"])),
        "catatan": bersih(data.get("catatan"), KUNCI_TEKS["catatan"], satu_baris=False),
    }


# Buka gambar apa pun: Pillow dulu (JPEG, PNG, WebP, GIF, BMP, TIFF, dll.), lalu dekoder bawaan Android (HEIC, AVIF, dll.)
def _buka_gambar(mentah: bytes):
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:                                    # HEIC/HEIF di komputer kalau pustakanya terpasang (opsional)
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:
        pass
    gagal = (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError)
    try:
        gambar = ImageOps.exif_transpose(Image.open(io.BytesIO(mentah)))
        gambar.load()
        return gambar
    except gagal:
        pass
    if droid.ON_ANDROID:
        try:
            gambar = Image.open(io.BytesIO(droid.decode_gambar(mentah)))
            gambar.load()
            return gambar
        except Exception:
            pass
    raise ReimburseError(422, "Foto tidak bisa dibaca. Coba pilih foto lain.")


# Ubah foto kiriman (data URL atau base64) jadi JPEG ringan
def siapkan_foto(isi) -> bytes:
    if not isinstance(isi, str) or not isi:
        raise ReimburseError(422, "Foto nota wajib dipilih.")
    if isi.startswith("data:"):
        isi = isi.split(",", 1)[-1]
    try:
        mentah = base64.b64decode(isi, validate=False)
    except (binascii.Error, ValueError):
        raise ReimburseError(422, "Foto tidak bisa dibaca. Coba pilih foto lain.")
    from PIL import Image

    gambar = _buka_gambar(mentah)
    gambar.thumbnail((MAX_SISI_FOTO, MAX_SISI_FOTO))
    if gambar.mode in ("RGBA", "LA", "P"):
        latar = Image.new("RGB", gambar.size, "white")
        gambar = gambar.convert("RGBA")
        latar.paste(gambar, mask=gambar.split()[-1])
        gambar = latar
    else:
        gambar = gambar.convert("RGB")
    out = io.BytesIO()
    gambar.save(out, "JPEG", quality=MUTU_FOTO, optimize=True)
    return out.getvalue()


def _tulis_foto(item_id: str, jpeg: bytes) -> None:
    jalur = berkas_foto(item_id)
    jalur.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=jalur.parent, suffix=".tmp")
    with os.fdopen(fd, "wb") as fh:
        fh.write(jpeg)
    os.replace(tmp, jalur)


# Bentuk yang dikirim ke halaman (tanpa jalur berkas)
def publik(item: dict) -> dict:
    return {k: item.get(k) for k in ("id", "dibuat", "tanggal", "nominal", "nama", "rekening", "bank", "catatan",
                                     "terkirim", "waktu_kirim")}


# Daftar reimburse; yang foto-nya hilang tetap ditampilkan
def daftar() -> list[dict]:
    with _kunci:
        return [publik(x) for x in _muat()]


def cari(item_id: str) -> dict:
    with _kunci:
        for item in _muat():
            if item["id"] == item_id:
                return item
    raise ReimburseError(404, "Reimburse tidak ditemukan.")


# Tambah reimburse baru
def tambah(data) -> dict:
    isian = periksa(data, True)
    jpeg = siapkan_foto(data.get("foto"))
    with _kunci:
        item_id = time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
        _tulis_foto(item_id, jpeg)
        item = {"id": item_id, "dibuat": datetime.now().isoformat(timespec="seconds"), **isian,
                "terkirim": False, "waktu_kirim": None}
        semua = _muat()
        semua.append(item)
        _simpan(semua)
        _catat_nama(item, semua)
    return publik(item)


# Ubah reimburse; foto hanya diganti kalau dikirim lagi
def ubah(item_id: str, data) -> dict:
    isian = periksa(data, False)
    jpeg = siapkan_foto(data.get("foto")) if data.get("foto") else None
    with _kunci:
        semua = _muat()
        for item in semua:
            if item["id"] == item_id:
                item.update(isian)
                if jpeg:
                    _tulis_foto(item_id, jpeg)
                _simpan(semua)
                _catat_nama(item, semua)
                return publik(item)
    raise ReimburseError(404, "Reimburse tidak ditemukan.")


# Tandai sudah atau belum terkirim
def tandai(item_id: str, terkirim: bool) -> dict:
    with _kunci:
        semua = _muat()
        for item in semua:
            if item["id"] == item_id:
                item["terkirim"] = bool(terkirim)
                item["waktu_kirim"] = datetime.now().isoformat(timespec="seconds") if terkirim else None
                _simpan(semua)
                return publik(item)
    raise ReimburseError(404, "Reimburse tidak ditemukan.")


# Hapus reimburse beserta fotonya
def hapus(item_id: str) -> None:
    with _kunci:
        semua = _muat()
        sisa = [x for x in semua if x["id"] != item_id]
        if len(sisa) == len(semua):
            raise ReimburseError(404, "Reimburse tidak ditemukan.")
        _simpan(sisa)
        try:
            berkas_foto(item_id).unlink()
        except OSError:
            pass


# Isi foto JPEG
def foto(item_id: str) -> bytes:
    cari(item_id)
    try:
        return berkas_foto(item_id).read_bytes()
    except OSError:
        raise ReimburseError(404, "Foto nota tidak ditemukan.")


# Format tanggal dan rupiah gaya Indonesia
def tanggal_id(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {BULAN[d.month - 1]} {d.year}"


def rupiah(angka: int) -> str:
    return "Rp " + f"{int(angka):,}".replace(",", ".")


# Rekening: nomor lalu bank dicetak tebal
def _rekening(item: dict) -> str:
    return " ".join(x for x in (item.get("rekening", ""), f"*{item['bank']}*" if item.get("bank") else "") if x)


# Teks WhatsApp per nota: Catatan, Tanggal, Nominal; Tanggal dan Nama dicetak tebal; baris kosong dilewati.
# Mode ringkas (2+ reimburse satu nama) tanpa Nama dan Rekening karena keduanya ada di teks total
def pesan(item: dict, ringkas: bool = False) -> str:
    baris = [f"Catatan: {item['catatan']}"] if item.get("catatan") else []
    baris += [f"Tanggal: *{tanggal_id(item['tanggal'])}*", f"Nominal: {rupiah(item['nominal'])}"]
    if not ringkas:
        if item.get("nama"):
            baris.append(f"Nama: *{item['nama']}*")
        if _rekening(item):
            baris.append(f"Rekening: {_rekening(item)}")
    return "\n".join(baris)


# Teks total satu nama: Nama, Rekening, lalu total nominal semua reimburse yang terkirim
def pesan_ringkasan(items: list[dict]) -> str:
    if not items:
        raise ReimburseError(400, "Permintaan tidak valid.")
    acuan = next((x for x in items if _rekening(x)), items[0])
    nama = next((x["nama"] for x in items if x.get("nama")), "")
    baris = [f"Nama: *{nama}*"] if nama else []
    if _rekening(acuan):
        baris.append(f"Rekening: {_rekening(acuan)}")
    baris.append(f"Total: {rupiah(sum(int(x['nominal']) for x in items))}")
    return "\n".join(baris)
