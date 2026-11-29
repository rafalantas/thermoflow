/* Read-only storage and backup status panel. */
(function(){
  'use strict';
  const $ = id => document.getElementById(id);
  const size = value => {
    if (!Number.isFinite(Number(value)) || Number(value) < 0) return '—';
    const bytes = Number(value);
    if (bytes < 1024) return bytes + ' B';
    const units = ['KB','MB','GB','TB'];
    let amount = bytes / 1024, unit = 0;
    while (amount >= 1024 && unit < units.length - 1) { amount /= 1024; unit++; }
    return amount.toLocaleString('pl-PL',{maximumFractionDigits:1}) + ' ' + units[unit];
  };
  const date = value => {
    if (!value) return 'Brak potwierdzenia';
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? 'Nieznana data' : parsed.toLocaleString('pl-PL');
  };
  function set(id, value){ if ($(id)) $(id).textContent = value; }
  async function load(){
    const note = $('backupStatusNote');
    try {
      const response = await ThermoFlowApi.get('/api/system/storage');
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      const db = data.database || {}, local = data.local_backup || {}, r2 = data.r2_backup || {};
      set('backupDbSize', size(db.total_bytes || db.bytes));
      set('backupDbMeta', 'Plik główny ' + size(db.bytes) + ' · WAL ' + size(db.wal_bytes) + ' · SHM ' + size(db.shm_bytes));
      const localAt = local.last_local_backup_at || (local.latest && local.latest.modified_at);
      set('backupLocalAt', date(localAt));
      set('backupLocalMeta', (local.last_local_backup_file || (local.latest && local.latest.file) || 'Brak pliku') +
        ' · ' + size(local.last_local_backup_bytes || (local.latest && local.latest.bytes)) + ' · retencja 48 h');
      set('backupR2At', date(r2.last_verified_at));
      set('backupR2Meta', (r2.snapshot || 'Brak potwierdzonego snapshotu') +
        ' · ' + size(r2.snapshot_bytes) + ' · retencja ' + (r2.retention_days || 90) + ' dni');
      const errors = [];
      if (local.last_error) errors.push('Backup lokalny: ' + local.last_error);
      if (r2.last_error) errors.push('Backup R2: ' + r2.last_error);
      if (errors.length) note.textContent = errors.join(' · ');
      else note.textContent = r2.last_verified_at
        ? 'R2: ostatnia kopia została odtworzona i przeszła kontrolę integralności. Dane odświeżane automatycznie.'
        : 'Brak potwierdzonego backupu R2. Sam status kontenera nie potwierdza kopii zdalnej.';
    } catch (_) {
      set('backupDbSize','Niedostępne'); set('backupLocalAt','Niedostępne'); set('backupR2At','Niedostępne');
      if (note) note.textContent = 'Nie udało się pobrać statusu bazy i kopii zapasowych.';
    }
  }
  if ($('backupRefresh')) $('backupRefresh').addEventListener('click', load);
  load();
  window.setInterval(load, 60000);
})();
