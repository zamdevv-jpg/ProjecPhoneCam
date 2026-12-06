# PhoneCam

HP jadi webcam lewat WiFi atau USB. Nggak perlu install app di HP — cuma buka
satu halaman di browser. Stream-nya bisa dipakai di Zoom, Google Meet, Discord,
Teams, atau OBS lewat **OBS Virtual Camera** (OBS sudah terpasang di PC ini).

```
HP (Chrome) --WiFi / HTTPS--\
                             >  PC :8443 -> buffer -> :8765 -> OBS
HP (Chrome) --USB / adb-----/
```

## Jalankan (WiFi)

1. Double-click `start.bat`.
2. Buka URL **HP (kamera)** yang muncul di console (otomatis dikopi ke clipboard)
   di Chrome HP. Contoh: `https://192.168.100.71:8443/`
3. Chrome bakal bilang **"Your connection is not private"** → tap
   **Advanced / Lanjutan** → **Proceed / Lanjutkan**. Ini normal: sertifikatnya
   dibuat lokal oleh tool ini, bukan dari internet.
4. Tap **Mulai kamera**, lalu **Izinkan** akses kamera.
5. Buka `http://127.0.0.1:8765/view` di PC buat lihat hasilnya.

HP dan PC harus di jaringan yang sama.

## USB — delay lebih kecil

USB bikin round-trip turun dari ~5-20 ms (WiFi) jadi ~1-2 ms dan jauh lebih
stabil, jadi 1080p/30fps aman. Tapi delay yang paling kerasa tetap interval
frame: 15fps = 66 ms, 30fps = 33 ms. Jadi setelah pindah ke USB, naikkan fps
ke 30 di halaman HP.

### Opsi A — USB tethering (tanpa adb)

1. Di HP: **Settings → Connection & sharing → USB tethering** → ON, lalu colok
   kabel. (Nama menu beda-beda per merek.)
2. Baru jalankan `start.bat` — sertifikat perlu tahu IP USB-nya.
3. Di console cari baris bertanda **`<- USB tethering`**, buka URL itu di Chrome HP.
4. Kalau IP USB belum muncul: nyalakan tethering dulu, lalu restart `start.bat`.

PC tetap dapat IP dari HP (biasanya `192.168.42.x`), dan server sudah listen di
semua adapter. Sertifikat sekarang mencakup semua IP lokal, jadi WiFi dan USB
bisa dipakai bergantian.

### Opsi B — adb reverse (paling bersih, tanpa peringatan sertifikat)

1. Di HP: aktifkan **Developer options → USB debugging**.
2. Colok kabel, terima prompt **"Allow USB debugging"**.
3. Jalankan `start-usb.bat`.
4. Di Chrome HP buka `http://localhost:8765/` (persis seperti itu, bukan IP).
5. Selesai — nggak ada peringatan sertifikat, karena `localhost` di HP diteruskan
   ke PC lewat kabel.

Tool otomatis mencari adb di `PATH` atau
`%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe`.
Forwarding cuma hidup selama kabel tersambung dan HP masih authorized; cabut
kabel = URL localhost berhenti bekerja (normal).

## Jadi webcam di Zoom / Meet / Discord / Teams

Paling gampang lewat OBS:

1. OBS → panel **Sources** → **+** → **Browser**.
2. URL: `http://127.0.0.1:8765/view?clean=1`
3. Width `1280`, Height `720` → OK.
4. Klik **Start Virtual Camera** di panel Controls OBS.
5. Di Zoom/Meet/Discord/Teams pilih kamera **OBS Virtual Camera**.

Alternatif di OBS: **+ → Media Source** → hilangkan centang *Local File* →
Input `http://127.0.0.1:8765/stream`.

Tanpa OBS (Discord/Zoom desktop): buka `http://127.0.0.1:8765/view`, lalu
share **window** itu. Di Zoom pilih "Share Screen → Window".

## Kalau bermasalah

| Gejala | Penyebab / solusi |
|---|---|
| HP nggak bisa buka link WiFi | Firewall Windows blokir. Saat pertama jalan, klik **Allow** untuk jaringan **Private**. Kalau prompt-nya kelewat: Windows Security → Firewall → Allow an app → `python.exe` (Private). |
| Kamera nggak muncul / izin nggak ditanya | Lewat WiFi harus `https://`. Lewat adb pakai `http://localhost:8765/`. |
| Layar HP mati, stream berhenti | Jangan kunci layar. Biarkan halaman tetap terbuka. Hemat baterai bisa mematikan browser. |
| Patah-patah / panas | Turunkan resolusi/fps/kualitas. Lewat USB biasanya aman di 720p/30. |
| IP berubah (ganti WiFi) | Jalankan ulang `start.bat`; sertifikat dibuat lagi untuk IP baru. |
| Port 8443/8765 dipakai | Server otomatis pindah ke port berikutnya. Pakai URL yang tercetak. |
| `adb tidak ditemukan` | Install Android platform-tools, atau pakai Opsi A (USB tethering). |
| `HP belum mengizinkan USB debugging` | Buka layar HP, terima prompt **Allow USB debugging**, lalu jalankan ulang. |
| URL `localhost` nggak kebuka di HP | Kabel/authorization/adb bermasalah. Cek `adb devices`; atau pakai Opsi A. |
| Stream dobel/nyangkut | Tutup tab HP, stop OBS source, lalu mulai lagi. |

## Opsi

```bat
python server.py --usb                 :: mode adb reverse (USB)
python server.py --https-port 8443 --http-port 8765
python server.py --ip 192.168.1.50     :: paksa satu IP untuk URL HP
python server.py --no-open             :: jangan buka browser otomatis
```

## Isi folder

- `server.py` — server HTTPS (HP) + HTTP (preview/OBS), tanpa dependency.
- `phone.html` — halaman kamera untuk HP.
- `view.html` — preview MJPEG untuk browser/OBS (`?clean=1` = tanpa overlay).
- `start.bat` — jalanin server (WiFi / USB tethering).
- `start-usb.bat` — jalanin server + adb reverse.
- `certs/` — sertifikat self-signed berisi semua IP lokal, dibuat otomatis.

Catatan: siapa pun di jaringan yang sama bisa membuka halaman ini dan mengirim
frame. Pakai di jaringan yang dipercaya. Kualitas kiriman default 720p/15fps.
