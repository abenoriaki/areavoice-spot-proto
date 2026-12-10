/**
 * Area Voice インタビュー v2 → Google スプレッドシート 書き込み用 Web アプリ（2026-12-09）
 *
 * 置き場所：書き込み先のスプレッドシートを開き、[拡張機能] → [Apps Script] に、このファイルの中身を貼り付ける。
 * 合言葉：  [プロジェクトの設定] → [スクリプト プロパティ] に WEBHOOK_SECRET を追加し、
 *           Vercel の環境変数 SHEETS_WEBHOOK_SECRET と同じ値を入れる（このファイルには書かない）。
 * 公開：    [デプロイ] → [新しいデプロイ] → 種類「ウェブアプリ」、実行ユーザー「自分」、
 *           アクセスできるユーザー「全員」→ 表示された URL（…/exec）を Vercel の SHEETS_WEBHOOK_URL に入れる。
 *
 * 動き：
 * - インタビューアプリから、1セッション分の行（1行＝回答1つ）がまとめて届く。
 * - 同じ session_id の行があれば消してから書き直す（「未完了」→「完了」の書き直しで二重にならない）。
 * - 書き込み先は統合マスターのタブ「01_AIインタビュー自動受信」。見出し（日本語28列・A〜AB列）は
 *   すでにある見出しの列名に合わせて書く（列の並びが違っても列名で合わせる）。足りない列は右端に足す。
 *   先頭8列（回答者ID・設問コード・回答・地点ID・時間帯・曜日・同行者・目的）は本体 Calibration Studio の
 *   日本語見出しと同じなので、そのまま CS に取り込める。
 * - 行の書き直しの判定には「セッションID」列（旧形式の「session_id」列でも可）を使う。
 * - 「=」「+」「-」「@」で始まる回答は、式として動かないよう先頭に ' を付けて文字として保存する。
 */

var SHEET_NAME = '01_AIインタビュー自動受信';
var SESSION_COLUMN_NAMES = ['セッションID', 'session_id'];

function findSessionColumn_(names) {
  for (var i = 0; i < SESSION_COLUMN_NAMES.length; i++) {
    var k = names.indexOf(SESSION_COLUMN_NAMES[i]);
    if (k >= 0) return k;
  }
  return -1;
}

function doPost(e) {
  var lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    var body = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('WEBHOOK_SECRET');
    if (!secret || body.secret !== secret) {
      return jsonOut_({ ok: false, error: 'BAD_SECRET' });
    }
    var columns = body.columns || [];
    var rows = body.rows || [];
    var sessionId = String(body.session_id || '');
    if (!sessionId || findSessionColumn_(columns) < 0) {
      return jsonOut_({ ok: false, error: 'BAD_PAYLOAD' });
    }

    var targetSheetName = String(body.sheet_name || '').trim() || SHEET_NAME;
    // シート名の安全長ガード（制御文字除外・最大60文字）
    targetSheetName = targetSheetName.replace(/[\r\n\t\\/?*\[\]:]/g, '').slice(0, 60) || SHEET_NAME;

    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var sh = ss.getSheetByName(targetSheetName) || ss.insertSheet(targetSheetName);

    // 見出し行：なければ作る。届いた列が足りなければ右端に足す
    var header;
    if (sh.getLastRow() === 0) {
      header = columns.slice();
      sh.getRange(1, 1, 1, header.length).setValues([header]);
      sh.setFrozenRows(1);
    } else {
      header = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0].map(String);
      columns.forEach(function (c) {
        var isDupSessionCol = SESSION_COLUMN_NAMES.indexOf(c) >= 0 && findSessionColumn_(header) >= 0;
        if (header.indexOf(c) < 0 && !isDupSessionCol) {
          header.push(c);
          sh.getRange(1, header.length).setValue(c);
        }
      });
    }

    // 同じセッションIDの既存行を消す（下から消す）
    var sidCol = findSessionColumn_(header) + 1;
    var last = sh.getLastRow();
    if (last > 1) {
      var sids = sh.getRange(2, sidCol, last - 1, 1).getValues();
      for (var i = sids.length - 1; i >= 0; i--) {
        if (String(sids[i][0]) === sessionId) {
          var end = i;
          while (i - 1 >= 0 && String(sids[i - 1][0]) === sessionId) i--;
          sh.deleteRows(i + 2, end - i + 1);
        }
      }
    }

    // 見出しの並びに合わせて書き込む
    if (rows.length > 0) {
      var out = rows.map(function (r) {
        return header.map(function (h) {
          var k = columns.indexOf(h);
          // シート側が旧形式の「session_id」、届いた列が「セッションID」（またはその逆）でも書けるようにする
          if (k < 0 && SESSION_COLUMN_NAMES.indexOf(h) >= 0) k = findSessionColumn_(columns);
          var v = k >= 0 ? r[k] : '';
          if (v === null || v === undefined) return '';
          if (typeof v === 'string' && /^[=+\-@]/.test(v)) return "'" + v;
          return v;
        });
      });
      sh.getRange(sh.getLastRow() + 1, 1, out.length, header.length).setValues(out);
    }
    return jsonOut_({ ok: true, written: rows.length });
  } catch (err) {
    return jsonOut_({ ok: false, error: 'SCRIPT_ERROR' });
  } finally {
    lock.releaseLock();
  }
}

function doGet() {
  return jsonOut_({ ok: true, service: 'areavoice-interview-sheet-webhook' });
}

function jsonOut_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
