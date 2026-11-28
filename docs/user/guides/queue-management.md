# Queue Management

The main table is your gallery queue — every row is a gallery with its status, progress, and settings. This guide covers all the ways to work with it.

## Adding Galleries

**Drag and drop** folders from your file manager into the gallery table. You can also drag archives (ZIP, RAR, 7Z) — BBDrop extracts them and queues the contents.

Other ways to add galleries:

- **File > Add Folders** — browse for one or more folders
- **Windows Explorer right-click** — if you've installed the context menu integration (Settings > Tools > Windows Explorer Integration)

Newly added galleries are scanned automatically to count images and calculate dimensions.

!!! tip
    You can add multiple folders at once — either drag them all in together, or select multiple folders in the Add Folders dialog.

## Tabs

Organize galleries into tabs for different projects or categories:

- **Ctrl+T** — Create a new tab
- **Ctrl+W** — Close the current tab (the Main tab can't be closed)
- **Ctrl+Tab / Ctrl+Shift+Tab** — Switch between tabs
- **Double-click** a tab to rename it
- **Right-click** a gallery and use **Move to tab...** to move it

The **All Tabs** view shows every gallery regardless of which tab it belongs to.

## Columns

Right-click the column header to show or hide columns. Over 25 columns are available:

**Core columns:** #, gallery name, uploaded, progress, status, status text, added, finished, action, size, transfer, renamed, template, image host, gallery_id

**Custom fields:** Custom1-4 (user-defined), Ext1-4 (from hooks)

**Other:** file hosts, hosts action, online status

Click a host icon in the file hosts column to open that gallery's Properties window at that host. Right-click an icon for **Copy Link**, **Check Online Status** and **Reupload**.

Columns can be reordered by dragging the headers. The Upload Workers table on the right also has configurable columns with nested metrics (bytes uploaded, files, speed, success rate — each trackable per session, today, or all-time).

## Inline Editing

Click directly on editable cells in the table to modify them:

- **Gallery name** — Click to rename
- **Template** — Click to select from dropdown
- **Image host** — Click to select from dropdown
- **Custom1-4** — Click to enter freeform text

Press **Enter** to save and move to the next row. Press **Escape** to cancel.

Double-clicking a **Custom1-4** or **Ext1-4** cell also edits it in place. Double-clicking any other cell opens the gallery's Properties window, described next.

## Gallery Properties Window

The Properties window shows everything about one gallery in one place and lets you act on it: where its images went, where its archive went, the BBCode built from those links, and the forum posts made from it. Its left column, headed **Details**, shows the gallery's cover and thumbnails and a list of its values, including the Custom and Ext fields whose table columns you've hidden. Columns that only draw something, such as the order number, status icon, progress bar, action and file host columns, aren't listed: the steps on the right cover them.

### Open it

- **Double-click** a gallery row, whatever its status. Cells in the Custom1-4 and Ext1-4 columns still edit in place.
- **Right-click** a single gallery and select **Properties...**.
- **Click** a host icon in the **File Hosts** column. The window opens with that host's row in view and briefly highlighted. Double-clicking an icon does the same.

Double-clicking a gallery no longer opens the BBCode viewer or starts an upload. Get the BBCode from the right-click menu (**View BBCode**, **Copy BBCode**), from **Ctrl+C** on the selected rows, or from the **BBCode** step of this window.

Each gallery has one window. Opening it again brings the existing window to the front. The windows are non-modal, so you can keep several open and keep working in the main window. A window updates while it's open, and it closes if you remove the gallery from the queue.

The **Actions ▾** button at the right of the tab row opens the gallery's right-click menu for this one gallery, so the menu's actions (**Start Selected**, **Cancel Upload**, **Retry Upload**, **Rescan for New Images**, **Rename Gallery**, **Move to tab...**, **Delete Selected** and the rest) are available from the window. Here they act on this gallery, whatever is selected in the table. **Properties...** is left out, because the window is open already. A status line at the bottom of the window shows the result of what you start from it.

### Overview tab

The **Overview** tab has three parts.

**Attention bar.** When something needs action, a bar at the top lists each problem as a link: an offline or failed file host (for example "Keep2Share link is offline"), a failed gallery, images that are offline on the image host, or a missing folder (or video file). The bar is red when a problem is a failure and amber otherwise. Click a problem to scroll to its step or row, where the row's own button does the fix, for example **Reupload** or **Retry**. With two or more fixable problems the bar also has one **Fix All (N)** button, which queues every fix without asking. Offline images have no fix, because BBDrop can't reupload missing images. Click that line, for example "3 images are offline on IMX.to", to open the **Files** tab with those images selected. A missing folder opens the **Files** tab too. The bar is hidden when nothing needs action.

**Left column.** The left column, headed **Details**, shows the gallery's cover and values:

- The cover, shown whole at its own shape. When you haven't chosen one it shows the first image. For a video it shows the screenshot sheet when one exists. With no image there's no box, and the column starts with the thumbnails or the fields.
- A strip of five tiles: the next four images and a **+N** tile, or up to five images. Click an image to open the **Files** tab with that file selected. Click **+N** to open the **Files** tab with nothing selected.
- One fact per field: **Folder:**, **Tab:**, **Added:**, **Finished:**, **Images:** (not for a video), **Size:**, **Transfer:**, **Template:**, **Image host:**, **Gallery ID:**, **Renamed:**, **Cover:** (the cover's file name), **Custom1:** to **Custom4:** and **Ext1:** to **Ext4:**. An empty value reads "—". **Renamed:** shows **Yes** or **No** for an IMX.to gallery with a gallery ID, and "—" otherwise. The **Folder:** value shows the path with your system's separators.
- **Template**, **Image host** and the Custom and Ext fields are editable here. Click the **Template:** or **Image host:** value to pick from a menu. Click a Custom or Ext field to type, then press **Enter** or click away to save. Changing the template regenerates the BBCode of a completed gallery, as it does from the table. The image host can't change once a gallery has started uploading or has completed, and then shows as plain text with a tooltip. Empty Custom and Ext fields fold under **Show Empty Fields ▾**, which reads **Hide Empty Fields ▴** once open.

**Right column.** The right column is a timeline of five steps, in the order things happen. Each step's circle shows whether it's done (✓, only once the step is verified, for example every host checked online), needs attention (!), is in progress or hasn't started (its number).

| Step | What it shows and does |
|---|---|
| **Images** | How many images have uploaded (**Uploaded:** 87/87), with a progress bar and **Transfer:** during an upload. **Start** for a gallery that hasn't started, and an **Error:** line and **Retry Upload** for one that failed. **Rescan for New Images** appears for a gallery whose scan failed. The folder button (**Open Folder**) opens the gallery's folder. |
| **Image host** | One row with the host's icon and name, its status ("87/87 online", "Not checked", "Not uploaded" or, for an upload in progress, "40/87 uploaded"), when the images were sent and last checked, and the gallery's link. Buttons open the gallery (**Open Gallery Link**) and copy its link (**Copy Link**). The **More** menu has **Check Online Status**. |
| **File hosts** | One row for each enabled file host and for each host with an upload record for this gallery. **Archive size:** and **Parts:** show what was sent. The **Send to Another Host ▾** button sends the gallery to a host that's switched off. See below. |
| **BBCode** | The first three lines of the BBCode. **Copy BBCode** copies it, **Regenerate BBCode** rebuilds it from the current template, and **View BBCode** opens the BBCode viewer. Before the gallery completes, the step reads "Not made yet". |
| **Forum** | One row for each forum post, in the columns **Destination**, **Status**, **Posted** and **Link**. A failed post has an **Error:** line under it. A post that's out of date has **Update Stale Post**, and a post with a link has an **Open Link** button. **Post to Forum…** opens the forum composer once the gallery is complete. With no posts yet, the row reads **Not posted** with the gallery's forum destinations, or "No destination set for this tab". |

Each file host row has the columns **Host** (the host's icon and name), **Status** (**Online**, **Offline**, **Failed**, **Uploading** with its percentage, **Queued**, **Not sent** or **Sent**), **Sent**, **Checked** and **Link** (the full download link), then its buttons. A failed row shows its reason on a line under it, as "Error: <reason>". When a check ran after the upload but couldn't tell, the status is **Sent**, **Checked** has the time, and a tooltip says the check couldn't tell. A row has at most one labelled button, the fix for its state:

| State | Button |
|---|---|
| Not sent | **Upload** |
| Failed | **Retry** (the reason is shown under the row) |
| Offline | **Reupload** (the link is struck through) |
| Uploading | none; a progress bar and a **Cancel Upload** button |
| Online | none; a **Copy Link** button |

The row's **More** menu shows what applies to the row's state: **Check Online Status** (once the archive is sent), **Reupload** (for an upload that's online or not yet checked; an offline row has the **Reupload** button instead) and **Open Link** (when there's a link). A row with a link also has a **Copy Link** button. **Check Online Status** checks this one gallery on that host. On hosts that need the account's file list it can take a few seconds, and only one check runs at a time.

### Files tab

The **Files** tab has a toolbar, the file list and a details pane.

- **Toolbar.** **Add Files**, **Remove**, **Select All**, **Select Invalid (N)** and **Select Offline (N)**. **Select All** selects every file. **Select Invalid** selects the invalid files and the failed uploads. **Select Offline** selects the images the last check found offline. A select button whose count is 0 is disabled.
- **File list.** The columns are **Name**, **Dimensions**, **Size**, **Status**, **Uploaded** and **On <host>** (for example **On IMX.to**). Each name has a small thumbnail, and the gallery's cover is marked "(cover)". **Status** reads **Pending**, **Uploaded**, **Invalid**, **Failed**, **Added** or **Removed**. **Uploaded** shows when the image uploaded, and is blank when it hasn't. **On <host>** reads **Online**, **Offline** or **Not checked**, and is blank for a file that hasn't uploaded. Dimensions are in pixels, for example "4000 × 3000".
- **Details pane.** Select one file to see a preview, its name, and its **Path**, **Dimensions**, **Size**, **Image** link and **Thumbnail** link. A **Problem** row appears for an invalid file or a failed upload. Below are **Set as Cover** and three icon buttons: **Copy Image Link**, **Open** and **Show in Folder**.

Changes to the file list wait until you apply them:

- **Add Files** (or dropping files on the tab) marks files as new. **Remove** strikes files through.
- A pending strip with **Apply** and **Discard** appears under the toolbar while changes are waiting, for example "2 files to add, 1 to remove. Nothing changes on disk until you apply." **Discard** undoes the changes and touches nothing on disk.
- **Apply** copies the new files into the gallery folder and moves removed files to the Recycle Bin. If a drive has no Recycle Bin, BBDrop deletes nothing and tells you. Then it rescans the folder, and a completed gallery becomes incomplete when it gains images.
- Closing the window with changes waiting asks whether to **Apply**, **Discard** or **Cancel**. So does starting the upload from the window (**Start** in the **Images** step or **Start Selected** in the **Actions ▾** menu), because the upload would send the folder as it is. If **Apply** can't apply the changes, the window shows the **Files** tab with the reason, and nothing closes or starts.

If you add a file with the same name as one already in the gallery, BBDrop asks before replacing it, and the old file goes to the Recycle Bin when you apply. In a completed gallery BBDrop doesn't replace a file that has already uploaded. You can't remove files that were already in a completed gallery, though you can remove files you've just added and haven't applied. A removal marked before the gallery completed isn't applied once it has: the file stays, and **Apply** says why. **Add Files** and **Remove** are both locked while the gallery is queued or uploading.

For a video, the tab shows the video file and a **Preview Screenshot Sheet** button.

If the gallery's folder has moved or been deleted, the tab shows "Folder missing: <path>" ("File missing: <path>" for a video) under the toolbar and lists the images recorded when the gallery was uploaded, with their sizes and upload times. That list is read-only: you can't add, remove, open or set a cover from it. The tab follows the folder while the window is open: if the folder goes, the tab switches to that list, and if it comes back, the tab lists the folder again (unless changes are waiting; discarding them brings it back).

### Dropping files on a row

Dropping image files on a gallery's row in the table copies them into the gallery folder after you confirm. BBDrop never overwrites a file of the same name this way: it reports which files it couldn't add instead. To replace a file, use the **Files** tab.

## Context Menu

Right-click selected galleries for all available actions:

### Upload Actions
- **Start Selected** — Begin uploading
- **Cancel Upload** — Cancel a queued or in-progress upload
- **Retry Upload** — Retry a failed upload

### File Actions
- **Open Folder** — Open the gallery folder in your file manager
- **Properties...** — Open the gallery's [Properties window](#gallery-properties-window)
- **Rename Gallery** — Change the gallery name

### Scanning
- **Rescan for New Images** — Look for images added to the folder since the last scan (preserves existing uploads)
- **Rescan All Items** — Full rescan of the gallery
- **Reset Gallery** — Completely reset and rescan from scratch

### Completed Gallery Actions

- **View BBCode** — Preview the generated BBCode
- **Copy BBCode** — Copy to clipboard (Ctrl+C also works)
- **Regenerate BBCode** — Re-generate from current template
- **Open Gallery Link** — Open the gallery URL in your browser
- **Check Online Status** — Verify images are still accessible

### Bulk Actions
- **Set template to...** — Change template for all selected galleries
- **Set image host to...** — Change image host for all selected galleries
- **Move to tab...** — Move selected galleries to a different tab
- **Delete Selected** — Remove from queue

## Queue Controls

- **Start** toolbar button — Start all queued galleries
- **Pause** — Pause active uploads
- **Clear Completed** — Remove completed galleries from the queue
- **Start uploads automatically** — Checkbox in Quick Settings to auto-start when scanning completes

## Keyboard Shortcuts

| Key | Action |
|---|---|
| Delete | Remove selected galleries |
| Ctrl+C | Copy BBCode for selected galleries |
| F2 | Rename selected gallery |
| Home | Jump to first gallery |
| End | Jump to last gallery |
| Enter | Save inline edit and move to next row |
