"""
AquaRemind - Aplikasi Desktop Pengingat Minum Air

Database: MySQL/MariaDB (XAMPP), dikelola lewat phpMyAdmin - http://localhost/phpmyadmin
Nyalakan Apache dan MySQL di XAMPP sebelum membuka aplikasi.

Pasang  : pip install customtkinter plyer pymysql pyinstaller
Jalankan: python pengingat_minum.py
Build   : python -m PyInstaller --noconfirm --clean --onefile --windowed --name AquaRemind --collect-all customtkinter --hidden-import plyer.platforms.win.notification pengingat_minum.py
"""

import hashlib
import hmac
import math
import os
import queue
import secrets
import threading
import time
from contextlib import closing
from datetime import date, datetime
from tkinter import Tk, messagebox

import customtkinter as ctk
import pymysql

try:
    from plyer import notification
except ImportError:
    notification = None


# ============================ KONSTANTA ============================
NAMA_APP = "AquaRemind"
TARGET_BAWAAN = 2000
MIN_TARGET, MAKS_TARGET = 500, 10000
MAKS_ML = 5000
MAKS_RIWAYAT = 100

# Pengaturan koneksi MySQL (nilai bawaan XAMPP: user "root" tanpa password).
DB_CONFIG = {
    "host": "127.0.0.1",
    "port": 3306,
    "user": "root",
    "password": "",
    "database": "catatan_minum",
}

LATAR = "#EAF6FB"
KARTU = "#FFFFFF"
GARIS = "#D3E9F3"
BIRU_TUA = "#0B3C5D"
BIRU = "#0A84C1"
BIRU_HOVER = "#086C9E"
TOSKA = "#14B8C4"
TOSKA_HOVER = "#0F97A1"
BIRU_MUDA = "#E3F4FB"
BIRU_MUDA_HOVER = "#CDEBF7"
ABU = "#6B8A9E"
MERAH = "#E5636B"
MERAH_HOVER = "#C94850"
HIJAU = "#1FA67A"


def huruf(ukuran=13, tebal=False):
    return ctk.CTkFont(family="Segoe UI", size=ukuran, weight="bold" if tebal else "normal")


# ============================ DATABASE =============================
SKEMA = (
    """CREATE TABLE IF NOT EXISTS users (
        id INT AUTO_INCREMENT PRIMARY KEY,
        nama_lengkap VARCHAR(100) NOT NULL,
        username VARCHAR(50) NOT NULL UNIQUE,
        password VARCHAR(255) NOT NULL
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS catatan (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        jumlah_ml INT NOT NULL,
        waktu DATETIME NOT NULL,
        INDEX (user_id, waktu),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS pengaturan (
        user_id INT PRIMARY KEY,
        interval_menit INT NOT NULL DEFAULT 30,
        aktif TINYINT NOT NULL DEFAULT 1,
        target_ml INT NOT NULL DEFAULT 2000,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
)


class Database:
    def __init__(self, config):
        self.config = dict(config, charset="utf8mb4", autocommit=True, connect_timeout=3)
        # Buat database dan tabel otomatis jika belum ada.
        tanpa_db = {k: v for k, v in self.config.items() if k != "database"}
        with closing(pymysql.connect(**tanpa_db)) as db, db.cursor() as kursor:
            kursor.execute(f"CREATE DATABASE IF NOT EXISTS `{config['database']}` "
                           "CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
        for perintah in SKEMA:
            self._ubah(perintah)
        # Database dari versi sebelumnya belum punya kolom target.
        if not self._ambil("SHOW COLUMNS FROM pengaturan LIKE 'target_ml'"):
            self._ubah("ALTER TABLE pengaturan ADD COLUMN target_ml INT NOT NULL DEFAULT 2000")

    def _buka(self):
        return pymysql.connect(**self.config)

    def _ubah(self, sql, data=None):
        with closing(self._buka()) as db, db.cursor() as kursor:
            return kursor.execute(sql, data)

    def _ambil(self, sql, data=None):
        with closing(self._buka()) as db, db.cursor() as kursor:
            kursor.execute(sql, data)
            return kursor.fetchall()

    # ---------- Akun ----------
    @staticmethod
    def _hash(password, garam):
        return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(garam), 200_000).hex()

    def daftar(self, nama, username, password):
        garam = secrets.token_hex(16)
        try:
            self._ubah("INSERT INTO users (nama_lengkap, username, password) VALUES (%s, %s, %s)",
                       (nama, username, f"{garam}${self._hash(password, garam)}"))
            return True
        except pymysql.err.IntegrityError:
            return False

    def masuk(self, username, password):
        baris = self._ambil("SELECT id, nama_lengkap, password FROM users WHERE username = %s", (username,))
        if not baris:
            return None
        user_id, nama, tersimpan = baris[0]
        garam, nilai = tersimpan.split("$", 1)
        if hmac.compare_digest(nilai, self._hash(password, garam)):
            return user_id, nama
        return None

    # ---------- CRUD catatan minum (selalu difilter dengan user_id) ----------
    def tambah(self, user_id, ml):
        self._ubah("INSERT INTO catatan (user_id, jumlah_ml, waktu) VALUES (%s, %s, %s)",
                   (user_id, ml, datetime.now().replace(microsecond=0)))

    def riwayat(self, user_id):
        baris = self._ambil("SELECT id, jumlah_ml, waktu FROM catatan WHERE user_id = %s "
                            "ORDER BY waktu DESC, id DESC LIMIT %s", (user_id, MAKS_RIWAYAT))
        return [(i, ml, waktu.isoformat(sep=" ")) for i, ml, waktu in baris]

    def total_hari_ini(self, user_id):
        return int(self._ambil("SELECT COALESCE(SUM(jumlah_ml), 0) FROM catatan "
                               "WHERE user_id = %s AND DATE(waktu) = %s",
                               (user_id, date.today()))[0][0])

    def ubah(self, user_id, catatan_id, ml):
        return self._ubah("UPDATE catatan SET jumlah_ml = %s WHERE id = %s AND user_id = %s",
                          (ml, catatan_id, user_id))

    def hapus(self, user_id, catatan_id):
        return self._ubah("DELETE FROM catatan WHERE id = %s AND user_id = %s", (catatan_id, user_id))

    # ---------- Pengaturan pengingat ----------
    def baca_pengaturan(self, user_id):
        baris = self._ambil("SELECT interval_menit, aktif FROM pengaturan WHERE user_id = %s", (user_id,))
        return (baris[0][0], bool(baris[0][1])) if baris else (30, True)

    def simpan_pengaturan(self, user_id, menit, aktif):
        self._ubah("INSERT INTO pengaturan (user_id, interval_menit, aktif) VALUES (%s, %s, %s) "
                   "ON DUPLICATE KEY UPDATE interval_menit = VALUES(interval_menit), aktif = VALUES(aktif)",
                   (user_id, menit, int(aktif)))

    def baca_target(self, user_id):
        baris = self._ambil("SELECT target_ml FROM pengaturan WHERE user_id = %s", (user_id,))
        return baris[0][0] if baris else TARGET_BAWAAN

    def simpan_target(self, user_id, target):
        self._ubah("INSERT INTO pengaturan (user_id, target_ml) VALUES (%s, %s) "
                   "ON DUPLICATE KEY UPDATE target_ml = VALUES(target_ml)", (user_id, target))


# ========================= NOTIFIKASI ==============================
class Pengingat:
    """Penjadwal notifikasi di thread terpisah. Thread tidak pernah menyentuh widget Tk;
    pesan untuk antarmuka dikirim lewat antrean (queue)."""

    def __init__(self, antrean):
        self.antrean = antrean
        self.berikutnya = None
        self._stop = threading.Event()

    def mulai(self, menit, nama):
        self.berhenti()
        self._stop = threading.Event()
        self.berikutnya = time.monotonic() + menit * 60
        threading.Thread(target=self._jalan, args=(self._stop, menit, nama), daemon=True).start()

    def berhenti(self):
        self._stop.set()
        self.berikutnya = None

    def _jalan(self, stop, menit, nama):
        while not stop.wait(menit * 60):
            self.berikutnya = time.monotonic() + menit * 60
            self.kirim(nama)

    def kirim(self, nama):
        threading.Thread(target=self._kirim, args=(nama,), daemon=True).start()

    def _kirim(self, nama):
        pesan = f"Halo {nama[:30]}, sudah waktunya minum segelas air."
        self.antrean.put("💧 " + pesan)  # pengingat di dalam aplikasi
        try:
            if notification is None:
                raise RuntimeError("plyer belum terpasang")
            notification.notify(title="💧 Waktunya Minum!", message=pesan,
                                app_name=NAMA_APP, timeout=8)
        except Exception as galat:
            self.antrean.put(f"⚠️ Notifikasi desktop gagal: {galat}")


# ========================= KOMPONEN UI =============================
class TombolAnimasi(ctk.CTkFrame):
    """Tombol dengan efek 'press-in'. Wadah berukuran tetap, tombol di dalamnya yang
    mengecil, sehingga tata letak di sekitarnya tidak ikut bergeser."""

    def __init__(self, master, text="", command=None, width=140, height=40,
                 fg_color=BIRU, hover_color=BIRU_HOVER, text_color="#FFFFFF",
                 font=None, corner_radius=14, anchor="center", border_width=0):
        super().__init__(master, width=width, height=height, fg_color="transparent")
        self.command = command
        self._jeda = None
        self.tombol = ctk.CTkButton(
            self, text=text, fg_color=fg_color, hover_color=hover_color, text_color=text_color,
            font=font or huruf(13, True), corner_radius=corner_radius, anchor=anchor,
            border_width=border_width, border_color=GARIS)
        self.tombol.place(relx=0.5, rely=0.5, anchor="center", relwidth=1, relheight=1)
        self.tombol.configure(cursor="hand2")
        self.tombol.bind("<ButtonPress-1>", self._tekan, add="+")
        self.tombol.bind("<ButtonRelease-1>", self._lepas, add="+")

    def _skala(self, lebar, tinggi):
        self.tombol.place_configure(relwidth=lebar, relheight=tinggi)

    def _batal_jeda(self):
        if self._jeda:
            self.after_cancel(self._jeda)
            self._jeda = None

    def _tekan(self, _event):
        self._batal_jeda()
        self._skala(0.97, 0.93)
        self._jeda = self.after(35, lambda: self._skala(0.94, 0.87))

    def _lepas(self, event):
        self._batal_jeda()
        self._skala(0.98, 0.95)
        self._jeda = self.after(45, lambda: self._skala(1, 1))
        # Aksi hanya dijalankan jika kursor dilepas masih di atas tombol.
        bawah = self.winfo_containing(event.x_root, event.y_root)
        if self.command and bawah is not None and f"{bawah}.".startswith(f"{self}."):
            self.winfo_toplevel().after(90, self.command)

    def atur(self, **opsi):
        self.tombol.configure(**opsi)

    def destroy(self):
        self._batal_jeda()
        super().destroy()


class GelasOmbak(ctk.CTkFrame):
    """Lingkaran berisi air bergelombang yang naik mengikuti progres."""

    def __init__(self, master, ukuran=190):
        super().__init__(master, fg_color="transparent")
        self.s = self._get_widget_scaling()
        self.px = int(ukuran * self.s)
        self.kanvas = ctk.CTkCanvas(self, width=self.px, height=self.px, bg=KARTU, highlightthickness=0)
        self.kanvas.pack()
        self.target = self.level = self.fase = 0.0
        self._jeda = None
        self._animasi()

    def atur(self, rasio):
        self.target = max(0.0, min(rasio, 1.0))
        self.persen = round(rasio * 100)

    persen = 0

    def _ombak(self, geser, amplitudo, warna):
        pusat = self.px / 2
        r = pusat - 10 * self.s
        dasar = pusat + r - 2 * r * self.level
        atas, bawah = [], []
        for i in range(61):
            x = pusat - r + 2 * r * i / 60
            setengah = math.sqrt(max(r * r - (x - pusat) ** 2, 0))
            y = dasar + math.sin(i / 60 * 3 * math.pi + self.fase + geser) * amplitudo * self.s
            y = min(max(y, pusat - setengah), pusat + setengah)
            atas += [x, y]
            bawah.append((x, pusat + setengah))
        for x, y in reversed(bawah):
            atas += [x, y]
        self.kanvas.create_polygon(atas, fill=warna, outline="")

    def _animasi(self):
        self.level += (self.target - self.level) * 0.08
        self.fase += 0.14
        c, p, s = self.kanvas, self.px, self.s
        c.delete("all")
        c.create_oval(4 * s, 4 * s, p - 4 * s, p - 4 * s, fill=BIRU_MUDA, outline=GARIS, width=3 * s)
        if self.level > 0.005:
            amplitudo = 5 if self.level < 0.97 else 1
            self._ombak(1.8, amplitudo, "#8FD8EE")
            self._ombak(0.0, amplitudo, "#1C9FD6")
        warna = "#FFFFFF" if self.level > 0.55 else BIRU_TUA
        c.create_text(p / 2, p / 2 - 8 * s, text=f"{self.persen}%", fill=warna,
                      font=("Segoe UI", -int(36 * s), "bold"))
        c.create_text(p / 2, p / 2 + 24 * s, text="tercapai", fill=warna,
                      font=("Segoe UI", -int(13 * s)))
        self._jeda = self.after(40, self._animasi)

    def destroy(self):
        if self._jeda:
            self.after_cancel(self._jeda)
        super().destroy()


def kartu(master, **opsi):
    return ctk.CTkFrame(master, fg_color=KARTU, corner_radius=22,
                        border_width=1, border_color=GARIS, **opsi)


def kolom_isian(master, petunjuk, rahasia=False, **opsi):
    return ctk.CTkEntry(master, placeholder_text=petunjuk, show="●" if rahasia else "",
                        height=42, corner_radius=12, border_color=GARIS, fg_color="#F7FCFE",
                        text_color=BIRU_TUA, font=huruf(13), **opsi)


# ======================== HALAMAN LOGIN ============================
class HalamanAkun(ctk.CTkFrame):
    def __init__(self, app, tab="masuk", username=""):
        super().__init__(app, fg_color=LATAR)
        self.app = app
        kotak = kartu(self, width=420)
        kotak.place(relx=0.5, rely=0.5, anchor="center")

        ctk.CTkLabel(kotak, text="💧", font=huruf(46), text_color=BIRU).pack(pady=(20, 0))
        ctk.CTkLabel(kotak, text=NAMA_APP, font=huruf(28, True), text_color=BIRU_TUA).pack()
        ctk.CTkLabel(kotak, text="Teman setia agar kamu tetap terhidrasi", font=huruf(13),
                     text_color=ABU).pack(padx=50)

        pemilih = ctk.CTkFrame(kotak, fg_color=BIRU_MUDA, corner_radius=16)
        pemilih.pack(fill="x", padx=36, pady=(16, 12))
        self.tab_tombol = {}
        for kolom, (kunci, label) in enumerate((("masuk", "Masuk"), ("daftar", "Daftar"))):
            t = TombolAnimasi(pemilih, label, command=lambda k=kunci: self.pilih_tab(k), height=36, width=150)
            t.grid(row=0, column=kolom, padx=4, pady=4, sticky="ew")
            pemilih.grid_columnconfigure(kolom, weight=1)
            self.tab_tombol[kunci] = t

        self.form = ctk.CTkFrame(kotak, fg_color="transparent", width=348)
        self.form.pack(fill="x", padx=36, pady=(0, 24))
        self.pilih_tab(tab, username)

    def pilih_tab(self, tab, username=""):
        for kunci, t in self.tab_tombol.items():
            aktif = kunci == tab
            t.atur(fg_color=BIRU if aktif else BIRU_MUDA,
                   hover_color=BIRU_HOVER if aktif else BIRU_MUDA_HOVER,
                   text_color="#FFFFFF" if aktif else BIRU_TUA)
        for anak in self.form.winfo_children():
            anak.destroy()

        self.isian = {}
        daftar_isian = [("username", "👤  Username", False), ("password", "🔒  Password", True)]
        if tab == "daftar":
            daftar_isian.insert(0, ("nama", "📝  Nama lengkap", False))
            daftar_isian.append(("ulang", "🔒  Ulangi password", True))
        aksi = self.proses_daftar if tab == "daftar" else self.proses_masuk
        for kunci, petunjuk, rahasia in daftar_isian:
            e = kolom_isian(self.form, petunjuk, rahasia)
            e.pack(fill="x", pady=4)
            e.bind("<Return>", lambda _e, f=aksi: f())
            self.isian[kunci] = e
        if username:
            self.isian["username"].insert(0, username)
        self.pesan = ctk.CTkLabel(self.form, text="", font=huruf(12), text_color=MERAH,
                                  height=22, wraplength=330)
        self.pesan.pack(pady=2)
        TombolAnimasi(self.form, "Buat Akun  ✨" if tab == "daftar" else "Masuk  →",
                      command=aksi, height=46, font=huruf(15, True)).pack(fill="x")

    def proses_masuk(self):
        if "nama" in self.isian:
            return
        username = self.isian["username"].get().strip()
        password = self.isian["password"].get()
        if not username or not password:
            self.pesan.configure(text="Username dan password wajib diisi.")
            return
        hasil = self.app.db.masuk(username, password)
        if hasil:
            self.app.buka_beranda(*hasil)
        else:
            self.pesan.configure(text="Username atau password salah.")

    def proses_daftar(self):
        if "nama" not in self.isian:
            return
        nama = self.isian["nama"].get().strip()
        username = self.isian["username"].get().strip()
        password = self.isian["password"].get()
        if not nama or not username or not password:
            galat = "Semua kolom wajib diisi."
        elif len(username) < 3 or " " in username:
            galat = "Username minimal 3 karakter, tanpa spasi."
        elif len(username) > 50 or len(nama) > 100:
            galat = "Nama maksimal 100 dan username maksimal 50 karakter."
        elif len(password) < 6:
            galat = "Password minimal 6 karakter."
        elif password != self.isian["ulang"].get():
            galat = "Ulangan password tidak sama."
        elif not self.app.db.daftar(nama, username, password):
            galat = "Username sudah dipakai."
        else:
            self.pilih_tab("masuk", username)
            self.app.toast("✅ Akun berhasil dibuat. Silakan masuk.")
            return
        self.pesan.configure(text=galat)


# ======================= HALAMAN UTAMA =============================
class HalamanUtama(ctk.CTkFrame):
    def __init__(self, app, user_id, nama):
        super().__init__(app, fg_color=LATAR)
        self.app, self.db = app, app.db
        self.user_id, self.nama = user_id, nama
        self.terpilih = None
        self.baris = {}
        self.yakin_hapus = False
        self.tanggal = date.today()
        self.nilai_bar = 0.0
        self.target_bar = 0.0
        self.menit, self.aktif = self.db.baca_pengaturan(user_id)
        self.target = self.db.baca_target(user_id)
        self._jeda_bar = self._jeda_jam = None

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self._buat_kepala()

        kiri = ctk.CTkScrollableFrame(self, width=330, fg_color="transparent",
                                      scrollbar_button_color=GARIS, scrollbar_button_hover_color=TOSKA)
        kiri.grid(row=1, column=0, sticky="nsew", padx=(12, 4), pady=(0, 12))
        self._kartu_progres(kiri)
        self._kartu_pengingat(kiri)

        kanan = ctk.CTkFrame(self, fg_color="transparent")
        kanan.grid(row=1, column=1, sticky="nsew", padx=(4, 18), pady=(0, 12))
        self._kartu_tambah(kanan)
        self._kartu_riwayat(kanan)

        self.muat_ulang()
        self._animasi_bar()
        self._terapkan_pengingat()
        self._detak()

    # ---------- Susunan antarmuka ----------
    def _buat_kepala(self):
        kepala = ctk.CTkFrame(self, fg_color=BIRU_TUA, corner_radius=22, height=76)
        kepala.grid(row=0, column=0, columnspan=2, sticky="ew", padx=18, pady=14)
        jam = datetime.now().hour
        salam = ("Selamat pagi" if 4 <= jam < 11 else "Selamat siang" if 11 <= jam < 15
                 else "Selamat sore" if 15 <= jam < 18 else "Selamat malam")
        nama = self.nama if len(self.nama) <= 28 else self.nama[:27] + "…"
        teks = ctk.CTkFrame(kepala, fg_color="transparent")
        teks.pack(side="left", padx=22, pady=12)
        ctk.CTkLabel(teks, text=f"🌊 {salam}, {nama}!", font=huruf(20, True),
                     text_color="#FFFFFF", height=28).pack(anchor="w")
        ctk.CTkLabel(teks, text="Satu teguk kecil, satu langkah sehat.", font=huruf(12),
                     text_color="#A9DCEF", height=20).pack(anchor="w")
        TombolAnimasi(kepala, "⎋  Keluar", command=self.app.keluar, width=110, height=38,
                      fg_color=MERAH, hover_color=MERAH_HOVER).pack(side="right", padx=20)

    def _kartu_progres(self, induk):
        k = kartu(induk)
        k.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(k, text="🎯 Target Harian", font=huruf(16, True),
                     text_color=BIRU_TUA).pack(pady=(14, 6))
        self.gelas = GelasOmbak(k)
        self.gelas.pack()
        self.label_total = ctk.CTkLabel(k, text="", font=huruf(18, True), text_color=BIRU_TUA)
        self.label_total.pack(pady=(8, 2))
        self.bar = ctk.CTkProgressBar(k, height=14, corner_radius=7, fg_color=BIRU_MUDA,
                                      progress_color=TOSKA)
        self.bar.pack(fill="x", padx=26)
        self.bar.set(0)
        self.label_status = ctk.CTkLabel(k, text="", font=huruf(12), text_color=ABU)
        self.label_status.pack(pady=(4, 4))

        atur = ctk.CTkFrame(k, fg_color="transparent")
        atur.pack(fill="x", padx=20, pady=(0, 14))
        ctk.CTkLabel(atur, text="Target", font=huruf(13), text_color=ABU).pack(side="left")
        self.isian_target = kolom_isian(atur, "ml", width=74, justify="center")
        self.isian_target.insert(0, str(self.target))
        self.isian_target.pack(side="left", padx=6)
        self.isian_target.bind("<Return>", lambda _e: self.simpan_target())
        ctk.CTkLabel(atur, text="ml", font=huruf(13), text_color=ABU).pack(side="left")
        TombolAnimasi(atur, "Simpan", command=self.simpan_target, width=76).pack(side="right")

    def _kartu_pengingat(self, induk):
        k = kartu(induk)
        k.pack(fill="x")
        ctk.CTkLabel(k, text="⏰ Pengingat Otomatis", font=huruf(16, True),
                     text_color=BIRU_TUA).pack(pady=(14, 4))
        baris = ctk.CTkFrame(k, fg_color="transparent")
        baris.pack(fill="x", padx=20, pady=4)
        ctk.CTkLabel(baris, text="Setiap", font=huruf(13), text_color=ABU).pack(side="left")
        self.isian_menit = kolom_isian(baris, "menit", width=64, justify="center")
        self.isian_menit.insert(0, str(self.menit))
        self.isian_menit.pack(side="left", padx=6)
        self.isian_menit.bind("<Return>", lambda _e: self.simpan_interval())
        ctk.CTkLabel(baris, text="menit", font=huruf(13), text_color=ABU).pack(side="left")
        TombolAnimasi(baris, "Simpan", command=self.simpan_interval, width=76).pack(side="right")

        self.label_hitung = ctk.CTkLabel(k, text="", font=huruf(13, True), text_color=BIRU)
        self.label_hitung.pack(pady=4)
        bawah = ctk.CTkFrame(k, fg_color="transparent")
        bawah.pack(fill="x", padx=16, pady=(0, 16))
        bawah.grid_columnconfigure((0, 1), weight=1, uniform="a")
        self.tombol_aktif = TombolAnimasi(bawah, "", command=self.alihkan_pengingat)
        self.tombol_aktif.grid(row=0, column=0, sticky="ew", padx=4)
        TombolAnimasi(bawah, "🔔 Tes", command=lambda: self.app.pengingat.kirim(self.nama),
                      fg_color=BIRU_MUDA, hover_color=BIRU_MUDA_HOVER,
                      text_color=BIRU_TUA).grid(row=0, column=1, sticky="ew", padx=4)

    def _kartu_tambah(self, induk):
        k = kartu(induk)
        k.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(k, text="➕ Catat Minum", font=huruf(16, True),
                     text_color=BIRU_TUA).pack(anchor="w", padx=20, pady=(14, 6))
        cepat = ctk.CTkFrame(k, fg_color="transparent")
        cepat.pack(fill="x", padx=16)
        cepat.grid_columnconfigure((0, 1), weight=1, uniform="b")
        for kolom, (ml, label, warna, hover) in enumerate((
                (250, "🥛  +250 ml", TOSKA, TOSKA_HOVER), (600, "🍶  +600 ml", BIRU, BIRU_HOVER))):
            TombolAnimasi(cepat, label, command=lambda m=ml: self.tambah(m), height=58,
                          fg_color=warna, hover_color=hover, font=huruf(17, True),
                          corner_radius=18).grid(row=0, column=kolom, sticky="ew", padx=4)
        manual = ctk.CTkFrame(k, fg_color="transparent")
        manual.pack(fill="x", padx=20, pady=(10, 16))
        TombolAnimasi(manual, "Tambah", command=self.tambah_manual, width=110,
                      height=42).pack(side="right")
        self.isian_manual = kolom_isian(manual, "Jumlah lain (ml)")
        self.isian_manual.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.isian_manual.bind("<Return>", lambda _e: self.tambah_manual())

    def _kartu_riwayat(self, induk):
        k = kartu(induk)
        k.pack(fill="both", expand=True)
        ctk.CTkLabel(k, text="📋 Riwayat Minum", font=huruf(16, True),
                     text_color=BIRU_TUA).pack(anchor="w", padx=20, pady=(12, 0))

        # Panel ubah/hapus dipasang di bawah lebih dulu agar tidak pernah terpotong.
        panel = ctk.CTkFrame(k, fg_color=BIRU_MUDA, corner_radius=16)
        panel.pack(side="bottom", fill="x", padx=14, pady=(4, 14))
        self.label_pilih = ctk.CTkLabel(panel, text="", font=huruf(12), text_color=ABU, height=20)
        self.label_pilih.pack(anchor="w", padx=14, pady=(8, 0))
        aksi = ctk.CTkFrame(panel, fg_color="transparent")
        aksi.pack(fill="x", padx=10, pady=(4, 10))
        self.tombol_hapus = TombolAnimasi(aksi, "🗑️ Hapus", command=self.hapus, width=120,
                                          fg_color=MERAH, hover_color=MERAH_HOVER)
        self.tombol_hapus.pack(side="right", padx=4)
        TombolAnimasi(aksi, "💾 Ubah", command=self.ubah, width=100).pack(side="right", padx=4)
        self.isian_ubah = kolom_isian(aksi, "ml baru", width=90)
        self.isian_ubah.pack(side="left", fill="x", expand=True, padx=4)
        self.isian_ubah.bind("<Return>", lambda _e: self.ubah())

        self.daftar = ctk.CTkScrollableFrame(k, fg_color="transparent", height=100,
                                             scrollbar_button_color=GARIS,
                                             scrollbar_button_hover_color=TOSKA)
        self.daftar.pack(fill="both", expand=True, padx=10, pady=4)

    # ---------- Read ----------
    def muat_ulang(self):
        total = self.db.total_hari_ini(self.user_id)
        rasio = total / self.target
        self.gelas.atur(rasio)
        self.target_bar = min(rasio, 1.0)
        self.label_total.configure(text=f"{total:,} / {self.target:,} ml".replace(",", "."))
        if total >= self.target:
            self.label_status.configure(text="🎉 Target hari ini tercapai. Hebat!", text_color=HIJAU)
            self.bar.configure(progress_color=HIJAU)
        else:
            self.label_status.configure(text=f"Kurang {self.target - total} ml lagi", text_color=ABU)
            self.bar.configure(progress_color=TOSKA)

        for anak in self.daftar.winfo_children():
            anak.destroy()
        self.baris = {}
        data = self.db.riwayat(self.user_id)
        if not data:
            ctk.CTkLabel(self.daftar, text="🐚\nBelum ada catatan. Yuk minum dulu!",
                         font=huruf(13), text_color=ABU).pack(pady=24)
        for catatan_id, ml, waktu in data:
            w = datetime.fromisoformat(waktu)
            hari = "Hari ini" if w.date() == date.today() else w.strftime("%d/%m/%Y")
            t = TombolAnimasi(self.daftar, f"  💧  {ml} ml        🕒 {hari}, {w:%H:%M}",
                              command=lambda i=catatan_id, m=ml: self.pilih(i, m), height=40,
                              anchor="w", fg_color="#F4FAFD", hover_color=BIRU_MUDA_HOVER,
                              text_color=BIRU_TUA, font=huruf(13), border_width=1)
            t.pack(fill="x", pady=2)
            self.baris[catatan_id] = t
        self._bersihkan_pilihan()

    def _bersihkan_pilihan(self):
        self.terpilih = None
        self.yakin_hapus = False
        self.tombol_hapus.atur(text="🗑️ Hapus")
        self.isian_ubah.delete(0, "end")
        self.label_pilih.configure(text="Klik salah satu catatan untuk mengubah atau menghapusnya.")

    def pilih(self, catatan_id, ml):
        if self.terpilih in self.baris:
            self.baris[self.terpilih].atur(fg_color="#F4FAFD", border_color=GARIS)
        self._bersihkan_pilihan()
        self.terpilih = catatan_id
        self.baris[catatan_id].atur(fg_color=BIRU_MUDA_HOVER, border_color=BIRU)
        self.isian_ubah.insert(0, str(ml))
        self.label_pilih.configure(text=f"Catatan dipilih: {ml} ml")

    # ---------- Create / Update / Delete ----------
    def _baca_angka(self, isian, maks=MAKS_ML, satuan="ml"):
        teks = isian.get().strip()
        if teks.isdecimal() and 1 <= int(teks) <= maks:
            return int(teks)
        self.app.toast(f"⚠️ Isi angka bulat 1 sampai {maks} {satuan}.")
        return None

    def tambah(self, ml):
        sebelum = self.db.total_hari_ini(self.user_id)
        self.db.tambah(self.user_id, ml)
        self.muat_ulang()
        if sebelum < self.target <= sebelum + ml:
            self.app.toast(f"🎉 Selamat! Target harian {self.target} ml tercapai.")
        else:
            self.app.toast(f"💧 +{ml} ml dicatat.")

    def tambah_manual(self):
        ml = self._baca_angka(self.isian_manual)
        if ml:
            self.isian_manual.delete(0, "end")
            self.tambah(ml)

    def ubah(self):
        if self.terpilih is None:
            self.app.toast("👆 Pilih catatan yang ingin diubah.")
            return
        ml = self._baca_angka(self.isian_ubah)
        if ml:
            self.db.ubah(self.user_id, self.terpilih, ml)
            self.muat_ulang()
            self.app.toast("✅ Catatan diperbarui.")

    def hapus(self):
        if self.terpilih is None:
            self.app.toast("👆 Pilih catatan yang ingin dihapus.")
        elif not self.yakin_hapus:
            self.yakin_hapus = True
            self.tombol_hapus.atur(text="Yakin hapus?")
        else:
            self.db.hapus(self.user_id, self.terpilih)
            self.muat_ulang()
            self.app.toast("🗑️ Catatan dihapus.")

    # ---------- Target harian ----------
    def simpan_target(self):
        teks = self.isian_target.get().strip()
        if not (teks.isdecimal() and MIN_TARGET <= int(teks) <= MAKS_TARGET):
            self.app.toast(f"⚠️ Isi target antara {MIN_TARGET} sampai {MAKS_TARGET} ml.")
            return
        self.db.simpan_target(self.user_id, int(teks))
        self.target = int(teks)
        self.muat_ulang()
        self.app.toast(f"🎯 Target harian diubah menjadi {self.target} ml.")

    # ---------- Pengingat ----------
    def simpan_interval(self):
        menit = self._baca_angka(self.isian_menit, 720, "menit")
        if menit:
            self.menit, self.aktif = menit, True
            self._terapkan_pengingat()
            self.app.toast(f"⏰ Pengingat aktif setiap {menit} menit.")

    def alihkan_pengingat(self):
        self.aktif = not self.aktif
        self._terapkan_pengingat()

    def _terapkan_pengingat(self):
        self.db.simpan_pengaturan(self.user_id, self.menit, self.aktif)
        if self.aktif:
            self.app.pengingat.mulai(self.menit, self.nama)
        else:
            self.app.pengingat.berhenti()
        self.tombol_aktif.atur(text="⏸ Matikan" if self.aktif else "▶ Aktifkan",
                               fg_color=ABU if self.aktif else HIJAU,
                               hover_color=BIRU_TUA if self.aktif else "#178561")
        self._tampilkan_hitung()

    def _tampilkan_hitung(self):
        berikutnya = self.app.pengingat.berikutnya
        if berikutnya is None:
            self.label_hitung.configure(text="Pengingat dimatikan")
            return
        sisa = max(0, math.ceil(berikutnya - time.monotonic()))
        jam, sisa = divmod(sisa, 3600)
        menit, detik = divmod(sisa, 60)
        awalan = f"{jam}:" if jam else ""
        self.label_hitung.configure(text=f"Berikutnya dalam {awalan}{menit:02d}:{detik:02d}")

    # ---------- Animasi & waktu ----------
    def _animasi_bar(self):
        selisih = self.target_bar - self.nilai_bar
        if abs(selisih) > 0.001:
            self.nilai_bar += selisih * 0.18
            self.bar.set(self.nilai_bar)
        self._jeda_bar = self.after(30, self._animasi_bar)

    def _detak(self):
        self._jeda_jam = self.after(1000, self._detak)
        if date.today() != self.tanggal:  # ganti hari: progres mulai dari nol
            self.tanggal = date.today()
            self.muat_ulang()
        self._tampilkan_hitung()

    def destroy(self):
        for jeda in (self._jeda_bar, self._jeda_jam):
            if jeda:
                self.after_cancel(jeda)
        super().destroy()


# =========================== APLIKASI ==============================
class Aplikasi(ctk.CTk):
    def __init__(self, db):
        super().__init__(fg_color=LATAR)
        self.title(f"{NAMA_APP} - Pengingat Minum Air")
        skala = ctk.ScalingTracker.get_window_scaling(self)
        lebar = min(1000, int(self.winfo_screenwidth() / skala) - 40)
        tinggi = min(740, int(self.winfo_screenheight() / skala) - 80)
        self.geometry(f"{lebar}x{tinggi}")
        self.minsize(min(880, lebar), min(560, tinggi))

        self.db = db
        self.antrean = queue.Queue()
        self.pengingat = Pengingat(self.antrean)
        self.halaman = None
        self.label_toast = None
        self._jeda_toast = None

        self.protocol("WM_DELETE_WINDOW", self.tutup)
        self._ganti_halaman(HalamanAkun(self))
        self._periksa_antrean()

    def _ganti_halaman(self, baru):
        if self.halaman:
            self.halaman.destroy()
        self.halaman = baru
        baru.pack(fill="both", expand=True)

    def buka_beranda(self, user_id, nama):
        self._ganti_halaman(HalamanUtama(self, user_id, nama))

    def keluar(self):
        self.pengingat.berhenti()
        while not self.antrean.empty():
            self.antrean.get_nowait()
        self._ganti_halaman(HalamanAkun(self))
        self.toast("👋 Kamu sudah keluar.")

    def toast(self, pesan, durasi=2800):
        if self.label_toast is None:
            self.label_toast = ctk.CTkLabel(self, fg_color=TOSKA_HOVER, text_color="#FFFFFF",
                                            corner_radius=18, font=huruf(13, True),
                                            height=40, wraplength=600)
        if self._jeda_toast:
            self.after_cancel(self._jeda_toast)
        # Warna sudut mengikuti latar di belakangnya (header gelap atau halaman terang).
        di_beranda = isinstance(self.halaman, HalamanUtama)
        self.label_toast.configure(text=f"   {pesan}   ", bg_color=BIRU_TUA if di_beranda else LATAR)
        self.label_toast.place(relx=0.5, y=32, anchor="n")
        self.label_toast.lift()
        self._jeda_toast = self.after(durasi, self.label_toast.place_forget)

    def _periksa_antrean(self):
        while not self.antrean.empty():
            self.toast(self.antrean.get_nowait(), 5000)
        self.after(500, self._periksa_antrean)

    def report_callback_exception(self, jenis, galat, jejak):
        if isinstance(galat, pymysql.Error):
            self.toast("⚠️ Database bermasalah. Pastikan MySQL di XAMPP berjalan.", 5000)
        else:
            super().report_callback_exception(jenis, galat, jejak)

    def tutup(self):
        self.pengingat.berhenti()
        self.destroy()


if __name__ == "__main__":
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    try:
        database = Database(DB_CONFIG)
    except (pymysql.Error, RuntimeError) as galat:
        akar = Tk()
        akar.withdraw()
        messagebox.showerror(NAMA_APP, "Tidak bisa terhubung ke database MySQL.\n\n"
                             "Buka XAMPP Control Panel, klik Start pada MySQL, "
                             f"lalu jalankan aplikasi lagi.\n\nDetail: {galat}")
        raise SystemExit(1)
    Aplikasi(database).mainloop()