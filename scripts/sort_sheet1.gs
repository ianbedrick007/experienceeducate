/**
 * Automatically sorts Bill Reviews in descending order (latest to oldest) by the "createdAt" column.
 *
 * Setup in Google Sheets:
 * 1. Open your Google Sheet -> Extensions -> Apps Script.
 * 2. Paste this code into Code.gs and save.
 * 3. Select `sortBillReviewsDescending` in the toolbar and click Run once to authorize and sort existing rows.
 * 4. Go to Triggers (alarm clock icon on the left) -> "+ Add Trigger":
 *    - Choose which function to run: onSheetChange
 *    - Select event source: From spreadsheet
 *    - Select event type: On change
 *    - Save.
 */

const SHEET_NAME = "Bill Reviews";
const SORT_COLUMN_HEADER = "createdAt";

function onSheetChange(e) {
  sortBillReviewsDescending();
}

function sortBillReviewsDescending() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    return;
  }

  try {
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(SHEET_NAME);
    if (!sheet) {
      throw new Error(`Sheet "${SHEET_NAME}" not found.`);
    }

    const lastRow = sheet.getLastRow();
    const lastCol = sheet.getLastColumn();
    if (lastRow <= 2 || lastCol < 1) {
      return; // Nothing to sort (only header or 1 data row)
    }

    // Find the "createdAt" column index dynamically from Row 1 headers
    const headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
    const sortColIndex = headers.findIndex(
      (h) => String(h).trim() === SORT_COLUMN_HEADER
    );

    if (sortColIndex === -1) {
      throw new Error(`Header "${SORT_COLUMN_HEADER}" not found in Row 1.`);
    }

    // Sort data rows (Row 2 to lastRow) descending (newest -> oldest)
    const dataRange = sheet.getRange(2, 1, lastRow - 1, lastCol);
    dataRange.sort({ column: sortColIndex + 1, ascending: false });
    SpreadsheetApp.flush();
  } finally {
    lock.releaseLock();
  }
}
