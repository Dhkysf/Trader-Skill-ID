# Trader Skill ID

English: [README.en.md](README.en.md)

Asisten analisis day-trading untuk agent AI (Claude Code, OpenAI Codex, Google Antigravity, Hermes Agent, OpenCode, Pi, Qwen Code, DeepSeek Harness, dan agent lain yang mendukung Agent Skills) untuk trader Indonesia: saham Indonesia (IDX/BEI) dan spot forex 24/5.

Gratis, lisensi MIT, tanpa daftar akun, tanpa API key. Semua skrip memakai Python standar (3.8+) yang membaca data publik: grafik Yahoo Finance dan feed RSS keuangan Indonesia.

Satu skill memindai ribuan grafik untuk mencari setup. Skill lain memantau berita terbaru. Ada yang mengawasi candle demi candle untuk momen masuk, ada yang memasang stop dan target sebelum Anda masuk, dan Time Machine memutar ulang sisa sesi 10.000 kali dari data 60 hari terakhir sebelum Anda mempertaruhkan uang.

Tidak ada order yang berjalan tanpa persetujuan Anda. Semua order selalu manual, dengan paper trading sebagai bawaan.

## Istilah singkat

- **ORB (Opening-Range Breakout)**: penembusan harga di atas atau di bawah rentang harga pembukaan (bawaan 15 menit pertama).
- **Range breakout**: kotak harga 12 candle 5 menit terakhir yang ikut bergeser; sinyal saat candle tutup di luar kotak.
- **Fresh / Stale**: sinyal <= 15 menit (fresh) vs sudah basi (stale, jangan dikejar).
- **ATR**: rata-rata gerak harga 14 candle terakhir, dipakai untuk jarak stop.
- **Stop (stop-loss)**: batas harga keluar otomatis jika skenario gagal, untuk membatasi rugi.
- **R**: satuan risiko awal per transaksi (1R = jarak dari harga masuk ke stop; 2R = dua kali jarak tersebut).
- **ARA/ARB**: Auto Rejection Atas / Bawah, batas kenaikan dan penurunan harga harian saham di IDX.
- **Pip**: satuan gerak harga terkecil di pasangan forex (0,0001 untuk EURUSD; 0,01 untuk USDJPY; 1 untuk USDIDR).
- **Lot**: satuan ukuran transaksi (100 lembar saham di IDX; 100.000 unit mata uang dasar di forex, minimum 0,01 lot).

## Daftar skill

| Perintah | Tugas | Pasar | Fungsi |
| --- | --- | --- | --- |
| `/trader-scanner` | Pemindai Grafik | IDX, Forex | Mencari setup harian, breakout rentang pembukaan (ORB), dan range breakout. |
| `/trader-news` | Pemantau Berita | IDX (RSS + harga), Forex (harga) | Memantau berita RSS Indonesia dan pergerakan harga harian. |
| `/trader-entry` | Penentu Masuk | IDX, Forex | Mengawasi candle demi candle untuk setup ORB, level, dan range, dengan label fresh/stale. |
| `/trader-exit` | Perencana Keluar | IDX, Forex | Menentukan stop (termasuk stop range dan ATR) dan target sebelum masuk, plus cek tick dan ARA/ARB. |
| `/trader-timemachine` | Time Machine | IDX, Forex | Simulasi 10.000 sesi + riwayat aturan yang sama pada 60 hari terakhir, termasuk setup range. |
| `/trader-budget` | Pengatur Modal | IDX, Forex | Menghitung ukuran lot sesuai batas rugi maksimal per transaksi. |
| `/trader-risk` | Pemeriksa Risiko | IDX, Forex | Mengecek setiap order terhadap aturan Anda: PASS atau BLOCK dengan alasan. |
| `/trader-broker` | Tiket Manual | IDX, Forex | Menampilkan tiket order manual, mencatat persetujuan "yes" dan hasil fill. |
| `/trader-autotrade` | Bridge MT5 Demo & Runner | Forex | Mengirim order forex ke MetaTrader 5 (khusus akun demo) via file bridge dan runner `autotrade.py` (`dry_run` / `demo`). |
| `/trader-alerts` | Pengingat Harga | IDX, Forex | Berbunyi saat harga, stop, target, bel buka, atau waktu tutup tercapai. |
| `/trader-journal` | Rekap & Uji Edge | IDX, Forex | Merekap transaksi tertutup (FIFO) atau CSV, lalu menguji edge (PSR/DSR/MinTRL) dan Kelly. |

Modul bersama: `/trader-core` - aturan pasar, jam bursa, hari libur, pembulatan tick (`markets/*.json`), serta statistik kuantitatif stdlib (`quant.py`).

Versi saat ini: 0.2.1 - lihat [CHANGELOG.md](CHANGELOG.md).

## Instalasi

Setiap skill menulis file kerja (`watchlist.json`, `plan.json`, `orders.json`, `state/`) ke dalam folder `trader\` di direktori kerja Anda. Memakai folder khusus menjaga file trading terpisah dari repositori kode.

Di PowerShell, pasang skill ke `.agents\skills\` di folder trading Anda:

```powershell
python install.py --agent agents --dest E:\Projects\Trading-Lab
```

Claude Code: pakai `--agent claude`.

Update ke versi baru:

```powershell
git pull
python install.py --agent agents --dest E:\Projects\Trading-Lab --force
```

Untuk workspace forex (`autotrade` + MT5 EA), satu perintah ini sekaligus meng-upgrade `trader\config.json` dan menyalin/mengompilasi ulang EA:

```powershell
git pull
python install.py --agent antigravity --dest "<Trading-FX>" --force --upgrade-config --mt5
```

Folder `trader\` dan `data\` tidak tersentuh.

Buka folder tersebut di agent Anda, mulai chat baru, lalu jalankan `/trader-news BBCA` (cara memanggil skill per agent ada di tabel di bawah).

Membutuhkan Python 3.8 atau lebih baru. Tidak perlu `pip install`.

Untuk konfigurasi awal, salin contoh konfigurasi ke `trader\config.json`:
- IDX: `skills\trader-budget\config.example.json`
- Forex: `skills\trader-budget\config.fx.example.json`

## Pasang di agent lain

Semua skill memakai standar terbuka [Agent Skills](https://agentskills.io/specification). Pastikan `trader-core` ikut tersalin sebagai folder sejajar (sibling) karena semua skrip mengimpor `..\trader-core\market.py`. Jika memakai `npx skills add Dhkysf/Trader-Skill-ID`, pastikan `trader-core` ikut terpilih.

| Agent | Perintah pasang | Cara memanggil skill | Lokasi file |
| --- | --- | --- | --- |
| Google Antigravity | `python install.py --agent antigravity --dest <folder>` atau `agy plugin install https://github.com/Dhkysf/Trader-Skill-ID` | `/trader-news BBCA` | `.agents\skills\` atau `~/.gemini/config/skills/` |
| Claude Code | `claude plugin marketplace add Dhkysf/Trader-Skill-ID` lalu `claude plugin install trader-skill-id@trader-skill-id` (atau `python install.py --agent claude --dest <folder>`) | `/trader-skill-id:trader-news BBCA` (plugin) atau `/trader-news BBCA` (lokal) | `.claude\skills\` atau `~/.claude/skills/` |
| OpenAI Codex | `python install.py --agent agents --dest <folder>` | `$trader-news BBCA` atau `/skills` | `.agents\skills\` atau `~/.agents/skills/` |
| DeepSeek Harness | `python install.py --agent agents --dest <folder>` | `/trader-news` atau minta di chat | `.agents\skills\` atau `.dsh\skills\` |
| OpenCode | `python install.py --agent agents --dest <folder>` | minta di chat atau `/trader-news` | `.agents\skills\` atau `.opencode\skills\` / `~/.config/opencode/skills/` |
| Hermes Agent | `python install.py --agent hermes --dest <folder>` (atau `--global`, atau tambah `~/.agents/skills` ke `skills.external_dirs` di `~/.hermes/config.yaml`) | `/trader-news BBCA` | `.agents\skills\` atau `~/.hermes/skills/trading/` |
| Pi coding agent | `python install.py --agent agents --dest <folder>` | `/skill:trader-news BBCA` atau minta di chat | `.agents\skills\` atau `~/.agents/skills/` / `.pi\skills\` |
| Qwen Code | `python install.py --agent agents --dest <folder>` (workspace harus di-trust untuk project skills) | `/trader-news BBCA` atau minta di chat | `.agents\skills\` atau `.qwen\skills\` |
| Multi-agent CLI | `npx skills add Dhkysf/Trader-Skill-ID` (harus menyertakan `trader-core`) | tergantung agent | folder skills agent |

Di luar cakupan paket ini: hook khusus agent, server MCP, dan pengajuan ke marketplace publik.

## Daftar saham IDX (`data\daftar-saham.csv`)

Untuk memindai seluruh saham IDX dengan `scan.py universe`:

1. Unduh file "Daftar Saham" dari `idx.co.id`.
2. Buka di Excel atau LibreOffice, lalu pilih **Save As CSV UTF-8** ke `data\daftar-saham.csv`.
3. Jalankan `python skills\trader-scanner\scan.py universe --from data\daftar-saham.csv`.

## Cara kerja dan perintah

Semua skill saling berbagi file di folder `trader\`:

```text
scanner -> news -> entry -> exit -> timemachine -> budget -> risk -> broker   (satu transaksi)
alerts: stop, target, tutup sebelum pasar tutup                                (saat posisi terbuka)
news                                                                           (terjadwal)
```

Perintah Python langsung (Windows PowerShell; gunakan `python3` dan `/` di macOS/Linux):

```powershell
python skills\trader-scanner\scan.py universe --from data\daftar-saham.csv
python skills\trader-scanner\scan.py daily
python skills\trader-scanner\scan.py orb --at 10:15
python skills\trader-scanner\scan.py orb --session london
python skills\trader-scanner\scan.py range
python skills\trader-news\news.py --tickers BBCA --hours 12
python skills\trader-entry\entry.py check BBCA --setup orb
python skills\trader-entry\entry.py check EURUSD --setup range --side sell
python skills\trader-entry\entry.py watch BBCA --every 30
python skills\trader-exit\exit.py plan --stop or-mid --target 1R --write
python skills\trader-exit\exit.py plan --from trader\entry.json --stop atr:1.5 --target 2R --write
python skills\trader-timemachine\timemachine.py run --write
python skills\trader-budget\size.py --write
python skills\trader-risk\check.py
python skills\trader-broker\ticket.py show
python skills\trader-alerts\alerts.py add --from-plan
python skills\trader-alerts\alerts.py check
python skills\trader-journal\journal.py stats
```

Untuk sinyal SELL, tambahkan `--side sell` saat menjalankan `entry.py`.

Menjalankan tes offline:

```powershell
.\check.bat nopause
python -m unittest discover -s tests -v
```

## Data dan keterlambatan

- **Saham IDX (Yahoo Finance `.JK`)**: data terlambat sekitar 10 menit.
- **Forex (Yahoo Finance `=X`)**: data bersifat real-time (keterlambatan 0 menit).
- **Gratis dan tidak resmi**: endpoint Yahoo Finance bukan API resmi; data bisa melambat, berubah, atau terkena batas permintaan (rate-limit). Selalu periksa harga langsung di aplikasi broker Anda sebelum bertindak.

## Aturan berubah

Aturan pasar disimpan di `skills\trader-core\markets\`, bukan di dalam skrip:

- **Batas ARA/ARB IDX**: di `skills\trader-core\markets\idx.json`, aturan saat ini berlaku sampai `valid_until` (`2026-12-31`, Peraturan II-A, Kep-00158/BEI/10-2026). Perbarui bagian `auto_rejection` jika BEI mengubah aturan.
- **Hari libur IDX tahunan**: daftar `holidays` dan `calendar_years` (`[2026]`) di `skills\trader-core\markets\idx.json` perlu diperbarui setiap tahun sesuai pengumuman BEI.
- **Profil Forex**: daftar pair, spread bawaan, dan aturan DST berada di `skills\trader-core\markets\fx.json`.

## Bridge MT5 Demo (Forex)

Khusus forex dan **hanya akun demo** (`ACCOUNT_TRADE_MODE_DEMO`). Persiapan di Windows:

1. Di MT5, buka **File > Open Data Folder**, salin `skills\trader-autotrade\mql5\TraderSkillBridge.mq5` ke `MQL5\Experts\`.
2. Buka MetaEditor (`F4`), compile `TraderSkillBridge.mq5` (`F7`, pastikan 0 error).
3. Di MT5, buka **Tools > Options > Expert Advisors**, centang **Allow algorithmic trading**.
4. Pasang EA ke satu chart (mis. `EURUSD` M5) dengan batas yang sama seperti `trader\config.json` (`AllowedSymbols`, `SymbolSuffix`, `MaxVolume`, `MaxPositions`, `DailyLossLimit`, `FlatTimeUTC`: `21:45` UTC musim dingin / `20:45` UTC musim panas).
5. Centang **Save password** saat login ke akun MetaQuotes-Demo.
6. Opsional: Task Scheduler Windows dapat menjalankan `terminal64.exe /config:"C:\path\to\start.ini"` dengan `[StartUp]` `Expert=TraderSkillBridge` (jangan pernah menaruh password di `start.ini`).
7. Matikan mode sleep Windows selama sesi trading berlangsung.

Di luar cakupan versi ini: loop keputusan otomatis (bagian 2), rem berita/kalender (bagian 3), akun live, dan VPS.

## Ketentuan penting

**Bukan saran investasi / bukan nasihat keuangan.** Perangkat lunak ini hanya membaca data publik dan melakukan perhitungan. Ia tidak mengetahui kondisi keuangan Anda dan tidak bisa meramal masa depan. Sebagian besar pelaku day trading mengalami kerugian. Anda bisa kehilangan uang. Putuskan sendiri, dan konsultasikan dengan penasihat berlisensi jika membutuhkan nasihat.

**Tidak ada order yang berjalan tanpa persetujuan "yes" dari Anda.** Hanya `/trader-broker` yang menyiapkan tiket order, dan hanya setelah `/trader-risk` memberi status PASS serta Anda mengetik `yes` secara eksplisit untuk order tersebut. Semua order selalu manual: Anda sendiri yang memasukkannya ke aplikasi broker. Set izin tool order di agent Anda ke `ask` (jangan `allow` / auto-approve), dan jangan aktifkan mode otomatis di workspace trading.

**Paper trading sebagai bawaan.** `"paper": true` dan `"broker": "manual"` adalah bawaan di `config.example.json` maupun `config.fx.example.json`.

**Forex hanya dengan broker berizin Bappebti.** Untuk transaksi forex, gunakan hanya pialang berjangka yang berizin dan diawasi oleh Bappebti (periksa daftar resmi di situs Bappebti sebelum menyetor dana).

**Time Machine adalah simulasi, bukan prediksi.** Hasilnya dibangun dari data 5 menit 60 hari terakhir. Masa depan bisa memunculkan hal baru seperti laporan keuangan, suspensi (halt), atau berita mendadak.

**Stop adalah rencana, bukan jaminan.** Saat pasar bergerak cepat atau terjadi gap (termasuk jeda istirahat siang IDX), harga eksekusi bisa lebih buruk dari harga stop.

**Pajak.** Tidak ada bagian dari perangkat ini yang merupakan saran pajak.

## Kredit

Berdasarkan [Jakeschincariol/day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) (MIT), upstream commit 3d0f4ef.
Statistik kuantitatif di `trader-core/quant.py` diimplementasikan ulang dalam Python stdlib dari [51bodila/quant-trading-math](https://github.com/51bodila/quant-trading-math) (MIT), Bailey & Lopez de Prado (2012, 2014), dan Kelly (1956).

## Lisensi

MIT.
