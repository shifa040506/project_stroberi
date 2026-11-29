CREATE TABLE IF NOT EXISTS ringkasan_harian (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  kebun_id INT UNSIGNED NOT NULL,
  tanggal DATE NOT NULL,
  jumlah_sensor INT UNSIGNED NOT NULL DEFAULT 0,
  jumlah_deteksi INT UNSIGNED NOT NULL DEFAULT 0,
  rata_suhu_udara DECIMAL(6,2) NULL,
  rata_kelembaban_tanah DECIMAL(6,2) NULL,
  penyakit_daun_terbanyak VARCHAR(40) NULL,
  kematangan_buah_terbanyak VARCHAR(20) NULL,
  kesimpulan TEXT NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_ringkasan_harian_kebun_tanggal (kebun_id, tanggal),
  CONSTRAINT fk_ringkasan_harian_kebun
    FOREIGN KEY (kebun_id) REFERENCES profil_kebun(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
