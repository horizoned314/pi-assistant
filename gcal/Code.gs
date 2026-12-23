/**
 * Edge Assistant <-> Google Calendar bridge (Google Apps Script web app).
 *
 * Setup (sekali, gratis, tanpa kartu): lihat gcal/README.md.
 * Script Properties: SECRET (wajib, acak panjang), CALENDARS (opsional, nama kalender
 * dipisah koma; kosong = semua kalender yang tidak disembunyikan), SHEET_ID (opsional;
 * kosong = spreadsheet "Edge Finance" dibuat otomatis lalu ID-nya disimpan).
 *
 * POST JSON {"secret", "op": "list"|"add"|"delete"|"sheet_upsert"|"sheet_pull", ...}
 *   -> JSON {"ok", ...}
 */
var MAX_DAYS = 120;
var COLS = ['id', 'tanggal', 'waktu', 'tipe', 'kategori', 'nominal', 'keterangan', 'status', 'diubah'];

function doPost(e) {
  var props = PropertiesService.getScriptProperties();
  var secret = props.getProperty('SECRET');
  var req;
  try {
    req = JSON.parse(e.postData.contents);
  } catch (err) {
    return out_({ok: false, error: 'bad json'});
  }
  if (!secret || secret.length < 24 || req.secret !== secret) {
    return out_({ok: false, error: 'unauthorized'});
  }
  try {
    if (req.op === 'list') return out_({ok: true, events: list_(req, props)});
    if (req.op === 'add') return out_({ok: true, event: add_(req)});
    if (req.op === 'delete') return out_({ok: true, deleted: delete_(req)});
    if (req.op === 'sheet_upsert') return out_({ok: true, updated: sheetUpsert_(req.rows || [])});
    if (req.op === 'sheet_pull') return out_({ok: true, rows: sheetPull_()});
    return out_({ok: false, error: 'bad op'});
  } catch (err) {
    return out_({ok: false, error: String(err).slice(0, 200)});
  }
}

function out_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
      .setMimeType(ContentService.MimeType.JSON);
}

function calendars_(props) {
  var wanted = (props.getProperty('CALENDARS') || '').split(',')
      .map(function (s) { return s.trim(); }).filter(String);
  return CalendarApp.getAllCalendars().filter(function (c) {
    return wanted.length ? wanted.indexOf(c.getName()) >= 0 : !c.isHidden();
  });
}

function list_(req, props) {
  var from = new Date(req.from), to = new Date(req.to);
  if (isNaN(from) || isNaN(to) || to - from > MAX_DAYS * 864e5) throw new Error('bad range');
  var events = [];
  calendars_(props).forEach(function (cal) {
    cal.getEvents(from, to).forEach(function (ev) {
      var popups = ev.getPopupReminders();
      events.push({
        id: ev.getId(),
        title: ev.getTitle() || '(tanpa judul)',
        start: ev.getStartTime().toISOString(),
        end: ev.getEndTime().toISOString(),
        all_day: ev.isAllDayEvent(),
        location: (ev.getLocation() || '').slice(0, 80),
        calendar: cal.getName().slice(0, 40),
        recurring: ev.isRecurringEvent(),
        lead: popups.length ? Math.min.apply(null, popups) : null,
        kind: ev.getTag('edge_kind') || 'event'
      });
    });
  });
  return events;
}

function add_(req) {
  var start = new Date(req.start), end = new Date(req.end);
  if (!req.title || isNaN(start) || isNaN(end) || end <= start) throw new Error('bad event');
  var ev = CalendarApp.getDefaultCalendar().createEvent(String(req.title).slice(0, 120), start, end,
      {location: String(req.location || '').slice(0, 80)});
  ev.setTag('edge_kind', req.kind === 'deadline' ? 'deadline' : 'event');
  if (typeof req.lead === 'number' && req.lead >= 0 && req.lead <= 40320) {
    ev.removeAllReminders();
    ev.addPopupReminder(req.lead);
  }
  return {id: ev.getId()};
}

function delete_(req) {
  var ev = CalendarApp.getEventById(String(req.id || ''));
  if (!ev) return false;
  if (ev.isRecurringEvent()) throw new Error('recurring event: hapus lewat Google Calendar');
  ev.deleteEvent();
  return true;
}

// --- Finance sheet -----------------------------------------------------------------

function sheet_() {
  var props = PropertiesService.getScriptProperties();
  var id = props.getProperty('SHEET_ID');
  var ss = id ? SpreadsheetApp.openById(id) : null, created = false;
  if (!ss) {
    ss = SpreadsheetApp.create('Edge Finance');
    props.setProperty('SHEET_ID', ss.getId());
    created = true;
  }
  var sh = ss.getSheetByName('Transaksi');
  if (!sh) {
    // Never rename the user's own sheets: only the blank first sheet of a file we created.
    sh = created ? ss.getSheets()[0].setName('Transaksi') : ss.insertSheet('Transaksi');
    sh.getRange(1, 1, 1, COLS.length).setValues([COLS]).setFontWeight('bold');
    sh.setFrozenRows(1);
    sh.getRange('A:C').setNumberFormat('@');  // keep id/date/time as text
    sh.getRange('F:F').setNumberFormat('#,##0');
    summary_(ss);
  }
  ensureTrigger_(ss);
  return sh;
}

function summary_(ss) {
  var s = ss.getSheetByName('Ringkasan') || ss.insertSheet('Ringkasan');
  s.clear();
  s.getRange('A1:D1').setValues([['Bulan', 'Masuk', 'Keluar', 'Selisih']]).setFontWeight('bold');
  s.getRange('A2').setFormula('=SORT(UNIQUE(FILTER(LEFT(Transaksi!B2:B,7),Transaksi!B2:B<>"")),1,FALSE)');
  s.getRange('B2').setFormula('=MAP(A2:A,LAMBDA(m,IF(m="",,SUMIFS(Transaksi!F:F,Transaksi!D:D,"masuk",Transaksi!H:H,"aktif",Transaksi!B:B,m&"*"))))');
  s.getRange('C2').setFormula('=MAP(A2:A,LAMBDA(m,IF(m="",,SUMIFS(Transaksi!F:F,Transaksi!D:D,"keluar",Transaksi!H:H,"aktif",Transaksi!B:B,m&"*"))))');
  s.getRange('D2').setFormula('=MAP(A2:A,LAMBDA(m,IF(m="",,SUMIFS(Transaksi!F:F,Transaksi!D:D,"masuk",Transaksi!H:H,"aktif",Transaksi!B:B,m&"*")-SUMIFS(Transaksi!F:F,Transaksi!D:D,"keluar",Transaksi!H:H,"aktif",Transaksi!B:B,m&"*"))))');
  s.getRange('F1:F2').setValues([['Saldo total'], ['']]).setFontWeight('bold');
  s.getRange('F2').setFormula('=SUMIFS(Transaksi!F:F,Transaksi!D:D,"masuk",Transaksi!H:H,"aktif")-SUMIFS(Transaksi!F:F,Transaksi!D:D,"keluar",Transaksi!H:H,"aktif")');
  s.getRange('H1').setValue('Pengeluaran bulan ini per kategori').setFontWeight('bold');
  s.getRange('H2').setFormula('=QUERY(Transaksi!A2:I,"select E, sum(F) where D=\'keluar\' and H=\'aktif\' and B starts with \'"&TEXT(TODAY(),"yyyy-mm")&"\' group by E order by sum(F) desc label sum(F) \'\'",0)');
  s.getRange('B:D').setNumberFormat('#,##0');
  s.getRange('F2').setNumberFormat('#,##0');
}

function sheetUpsert_(rows) {
  var sh = sheet_();
  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    var ids = sh.getLastRow() > 1 ? sh.getRange(2, 1, sh.getLastRow() - 1, 1).getValues().map(String) : [];
    var n = 0;
    rows.slice(0, 500).forEach(function (r) {
      if (!/^[0-9a-f]{6}$/.test(String(r.id))) return;
      var values = [COLS.map(function (c) { return r[c] === undefined ? '' : r[c]; })];
      var at = ids.indexOf(String(r.id));
      if (at >= 0) {
        sh.getRange(at + 2, 1, 1, COLS.length).setValues(values);
      } else {
        sh.appendRow(values[0]);
        ids.push(String(r.id));
      }
      n++;
    });
    return n;
  } finally {
    lock.releaseLock();
  }
}

function sheetPull_() {
  var sh = sheet_();
  if (sh.getLastRow() < 2) return [];
  var range = sh.getRange(2, 1, sh.getLastRow() - 1, COLS.length);
  var data = range.getValues();
  var dirty = false;
  var rows = data.map(function (v, i) {
    if (!v[0] && v[3] && v[5]) {  // row typed by hand in Sheets: give it an id
      v[0] = Utilities.getUuid().replace(/-/g, '').slice(0, 6);
      v[7] = v[7] || 'aktif';
      v[8] = new Date().toISOString();
      if (!v[1]) v[1] = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
      dirty = true;
    }
    var o = {};
    COLS.forEach(function (c, j) {
      var x = v[j];
      if (x instanceof Date) {
        x = c === 'waktu' ? Utilities.formatDate(x, Session.getScriptTimeZone(), 'HH:mm')
          : c === 'tanggal' ? Utilities.formatDate(x, Session.getScriptTimeZone(), 'yyyy-MM-dd')
          : x.toISOString();
      }
      o[c] = String(x);
    });
    return o;
  });
  if (dirty) range.setValues(data);
  return rows.filter(function (o) { return o.id; });
}

function ensureTrigger_(ss) {
  // Simple onEdit does not run for standalone scripts; install one bound to the file.
  var exists = ScriptApp.getProjectTriggers().some(function (t) {
    return t.getHandlerFunction() === 'stampEdit' && t.getTriggerSourceId() === ss.getId();
  });
  if (!exists) ScriptApp.newTrigger('stampEdit').forSpreadsheet(ss).onEdit().create();
}

/** Installable trigger: stamp manual edits so the Pi pulls them (newest change wins). */
function stampEdit(e) {
  var sh = e.range.getSheet();
  if (sh.getName() !== 'Transaksi' || e.range.getRow() < 2) return;
  var col = COLS.indexOf('diubah') + 1;
  if (e.range.getColumn() === col && e.range.getNumColumns() === 1) return;
  for (var r = e.range.getRow(); r <= e.range.getLastRow(); r++) {
    sh.getRange(r, col).setValue(new Date().toISOString());
  }
}

/**
 * Jalankan SEKALI dari editor (pilih setupFinance -> Run): memicu izin Google untuk Sheets
 * + trigger, lalu membuat spreadsheet "Edge Finance". Web app tidak bisa meminta izin sendiri.
 */
function setupFinance() {
  var sh = sheet_();
  Logger.log('Siap: ' + sh.getParent().getUrl());
}
