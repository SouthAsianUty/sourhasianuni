/**
 * ============================================================================
 * southasianuni.com — 5TB Google Drive Storage Bridge (Google Apps Script)
 * ============================================================================
 * HOW TO DEPLOY (2 MINUTES):
 * 1. Open https://script.google.com logged into your 5TB Gmail account.
 * 2. Click "New project" -> Delete existing code -> Paste this entire file.
 * 3. Change SHARED_SECRET below to any strong secret (e.g. "SAU_DRIVE_SECRET_2026").
 * 4. Click "Deploy" -> "New deployment" -> Type: "Web app"
 *      - Description: "SAU Papers Drive Bridge"
 *      - Execute as: "Me" (your 5TB Gmail account)
 *      - Who has access: "Anyone"
 * 5. Authorize Google Drive permissions when prompted.
 * 6. Copy the generated Web App URL (https://script.google.com/macros/s/.../exec)
 *    and paste BOTH the URL and SHARED_SECRET in:
 *    https://southasianuni.com/admin/papers -> "5TB Google Drive Cloud Storage"
 *    (or Railway Variables: GDRIVE_SCRIPT_URL & GDRIVE_WEBHOOK_SECRET).
 * ============================================================================
 */

var ROOT_FOLDER_NAME = "SAU_Papers";
var SHARED_SECRET = "SAU_DRIVE_SECRET_2026"; // <-- You can customize this secret

function getOrCreateFolder_(parent, folderName) {
  var clean = String(folderName || "General")
    .replace(/[\\/:*?"<>|]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .substring(0, 80) || "General";

  var folders = parent.getFoldersByName(clean);
  if (folders.hasNext()) {
    return folders.next();
  }
  return parent.createFolder(clean);
}

function getRootFolder_() {
  var folders = DriveApp.getFoldersByName(ROOT_FOLDER_NAME);
  if (folders.hasNext()) {
    return folders.next();
  }
  return DriveApp.createFolder(ROOT_FOLDER_NAME);
}

function jsonResponse_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet(e) {
  return jsonResponse_({
    success: true,
    service: "SAU Google Drive Storage Bridge",
    message: "Bridge is online. Use authenticated POST requests."
  });
}

function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return jsonResponse_({ success: false, error: "Empty request body" });
    }

    var data = JSON.parse(e.postData.contents);
    if (!data.secret || data.secret !== SHARED_SECRET) {
      return jsonResponse_({ success: false, error: "Unauthorized: Invalid secret key" });
    }

    var action = data.action || "";

    // 1. Health / Connection Verification
    if (action === "ping") {
      var root = getRootFolder_();
      return jsonResponse_({
        success: true,
        root_folder: root.getName(),
        root_folder_id: root.getId(),
        message: "Connected to Google Drive folder '" + root.getName() + "'!"
      });
    }

    // 2. Upload PDF into SAU_Papers / <Course> / <Subject> / <filename>
    if (action === "upload") {
      var b64 = data.content_base64 || "";
      if (!b64) {
        return jsonResponse_({ success: false, error: "Missing content_base64" });
      }

      var filename = String(data.filename || "SAU_Paper.pdf").replace(/[\\/:*?"<>|]+/g, "_");
      var courseName = data.course_name || "General";
      var subjectName = data.subject_name || "General";
      var makePublic = Boolean(data.make_public);

      var rootFolder = getRootFolder_();
      var courseFolder = getOrCreateFolder_(rootFolder, courseName);
      var subjectFolder = getOrCreateFolder_(courseFolder, subjectName);

      var bytes = Utilities.base64Decode(b64);
      var blob = Utilities.newBlob(bytes, "application/pdf", filename);
      var file = subjectFolder.createFile(blob);

      if (makePublic) {
        file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
      } else {
        file.setSharing(DriveApp.Access.PRIVATE, DriveApp.Permission.NONE);
      }

      var fileId = file.getId();
      return jsonResponse_({
        success: true,
        file_id: fileId,
        file_name: file.getName(),
        view_url: "https://drive.google.com/file/d/" + fileId + "/preview",
        download_url: "https://drive.google.com/uc?export=download&id=" + fileId
      });
    }

    // 3. Toggle Public/Private Sharing on Admin Approve / Reject
    if (action === "set_public") {
      var fid = data.file_id || "";
      if (!fid) {
        return jsonResponse_({ success: false, error: "Missing file_id" });
      }
      var targetFile = DriveApp.getFileById(fid);
      if (data.is_public) {
        targetFile.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
      } else {
        targetFile.setSharing(DriveApp.Access.PRIVATE, DriveApp.Permission.NONE);
      }
      return jsonResponse_({ success: true, file_id: fid, is_public: Boolean(data.is_public) });
    }

    // 4. Move Deleted Paper to Google Drive Trash
    if (action === "delete") {
      var delId = data.file_id || "";
      if (!delId) {
        return jsonResponse_({ success: false, error: "Missing file_id" });
      }
      var delFile = DriveApp.getFileById(delId);
      delFile.setTrashed(true);
      return jsonResponse_({ success: true, file_id: delId, trashed: true });
    }

    return jsonResponse_({ success: false, error: "Unknown action: " + action });
  } catch (err) {
    return jsonResponse_({ success: false, error: String(err) });
  }
}
