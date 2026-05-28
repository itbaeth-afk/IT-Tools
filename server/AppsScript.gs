/**
 * IT Asset Sync - Apps Script Web App
 *
 * Setup:
 * 1. Create a Google Sheet with sheets: Assets, Departments, Antiviruses, RepairTickets
 * 2. Paste this code in Extensions > Apps Script
 * 3. Set SHEET_ID and SECRET_TOKEN below
 * 4. Deploy > New deployment > Type: Web App
 *    - Execute as: Me
 *    - Who has access: Anyone
 * 5. Copy the Web App URL to client/config.json
 */

const SHEET_ID = 'PASTE_YOUR_GOOGLE_SHEET_ID_HERE';
const SECRET_TOKEN = 'CHANGE_ME_TO_A_LONG_RANDOM_STRING_AT_LEAST_32_CHARS';

const ASSET_HEADERS = [
  'SerialNumber', 'PCName', 'User', 'Department', 'Email', 'Phone',
  'Mainboard', 'BIOSVersion',
  'CPU', 'GPU',
  'RAM', 'RAMSlots', 'Storage',
  'OS', 'OSBuild', 'WindowsActivation',
  'Antivirus', 'AVExpireDate', 'LastSync'
];

function doGet(e)  { return handle_(e, 'GET'); }
function doPost(e) { return handle_(e, 'POST'); }

function handle_(e, method) {
  try {
    let params;
    if (method === 'POST' && e.postData && e.postData.contents) {
      params = JSON.parse(e.postData.contents);
    } else {
      params = e.parameter || {};
    }

    if (params.token !== SECRET_TOKEN) {
      return json_({ ok: false, error: 'Unauthorized' });
    }

    switch (params.action) {
      case 'ping':           return json_({ ok: true, version: 1 });
      case 'getOptions':     return json_(getOptions_());
      case 'getAsset':       return json_(getAsset_(params.serial));
      case 'submit':         return json_(submitAsset_(params.data));
      case 'addDepartment':  return json_(addOption_('Departments', params.name));
      case 'addAntivirus':   return json_(addOption_('Antiviruses', params.name));
      default:               return json_({ ok: false, error: 'Unknown action: ' + params.action });
    }
  } catch (err) {
    return json_({ ok: false, error: String(err) });
  }
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function sheet_(name) {
  const ss = SpreadsheetApp.openById(SHEET_ID);
  let sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name);
    if (name === 'Assets') {
      sh.appendRow(ASSET_HEADERS);
      sh.setFrozenRows(1);
    } else if (name === 'Departments' || name === 'Antiviruses') {
      sh.appendRow(['Name', 'CreatedAt']);
      sh.setFrozenRows(1);
    }
  }
  return sh;
}

function getOptions_() {
  const depts  = readColumn_(sheet_('Departments'));
  const avs    = readColumn_(sheet_('Antiviruses'));
  const emails = readUniqueAssetColumn_('Email');
  return { ok: true, departments: depts, antiviruses: avs, emails: emails };
}

function readColumn_(sh) {
  const last = sh.getLastRow();
  if (last < 2) return [];
  return sh.getRange(2, 1, last - 1, 1).getValues()
    .map(r => r[0])
    .filter(v => v !== '' && v !== null && v !== undefined)
    .map(String);
}

function readUniqueAssetColumn_(columnName) {
  const sh = sheet_('Assets');
  if (sh.getLastRow() < 2) return [];
  const headers = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
  const idx = headers.indexOf(columnName);
  if (idx < 0) return [];
  const values = sh.getRange(2, idx + 1, sh.getLastRow() - 1, 1).getValues();
  const seen = {};
  values.forEach(r => {
    const v = String(r[0]).trim();
    if (v) seen[v.toLowerCase()] = v;
  });
  return Object.values(seen);
}

function getAsset_(serial) {
  if (!serial) return { ok: true, asset: null };
  const sh = sheet_('Assets');
  const data = sh.getDataRange().getValues();
  if (data.length < 2) return { ok: true, asset: null };

  const headers = data[0];
  const serialIdx = headers.indexOf('SerialNumber');
  if (serialIdx < 0) return { ok: false, error: 'SerialNumber column missing' };

  for (let i = 1; i < data.length; i++) {
    if (String(data[i][serialIdx]) === String(serial)) {
      const asset = {};
      headers.forEach((h, j) => {
        let v = data[i][j];
        if (v instanceof Date) v = Utilities.formatDate(v, Session.getScriptTimeZone(), 'yyyy-MM-dd');
        asset[h] = v;
      });
      return { ok: true, asset: asset };
    }
  }
  return { ok: true, asset: null };
}

function submitAsset_(data) {
  if (!data || !data.SerialNumber) return { ok: false, error: 'Missing SerialNumber' };

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const sh = sheet_('Assets');
    const range = sh.getDataRange().getValues();
    const headers = range[0];
    const serialIdx = headers.indexOf('SerialNumber');

    const row = headers.map(h => (data[h] !== undefined && data[h] !== null) ? data[h] : '');

    let foundRow = -1;
    for (let i = 1; i < range.length; i++) {
      if (String(range[i][serialIdx]) === String(data.SerialNumber)) {
        foundRow = i + 1;
        break;
      }
    }

    if (foundRow > 0) {
      sh.getRange(foundRow, 1, 1, row.length).setValues([row]);
      return { ok: true, action: 'updated', row: foundRow };
    } else {
      sh.appendRow(row);
      return { ok: true, action: 'inserted', row: sh.getLastRow() };
    }
  } finally {
    lock.releaseLock();
  }
}

function addOption_(sheetName, name) {
  if (!name) return { ok: false, error: 'Empty name' };
  const trimmed = String(name).trim();
  if (!trimmed) return { ok: false, error: 'Empty name' };

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const sh = sheet_(sheetName);
    const existing = readColumn_(sh).map(v => v.toLowerCase());
    if (existing.includes(trimmed.toLowerCase())) {
      return { ok: true, added: false, name: trimmed };
    }
    sh.appendRow([trimmed, new Date()]);
    return { ok: true, added: true, name: trimmed };
  } finally {
    lock.releaseLock();
  }
}

/**
 * Run this once from the Apps Script editor to initialize sheets.
 */
function setupSheets() {
  sheet_('Assets');
  sheet_('Departments');
  sheet_('Antiviruses');
  Logger.log('Sheets ready');
}
