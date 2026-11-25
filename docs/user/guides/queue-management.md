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

**Custom fields:** Custom1-4 (user-defined), ext1-4 (from hooks)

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

Double-clicking a **Custom 1-4** or **Ext 1-4** cell also edits it in place. Double-clicking any other cell opens the gallery's Properties window, described next.

## Gallery Properties Window

The Properties window shows everything about one gallery in one place and lets you act on it: where its images went, where its archive went, the BBCode built from those links, and the forum posts made from it. Its left column shows the gallery's cover and thumbnails and a **Properties** list of its values, including the Custom and Ext fields whose table columns you've hidden. Columns that only draw something, such as the order number, status icon, progress bar, action and file host columns, aren't listed: the steps on the right cover them.

### Open it

- **Double-click** a gallery row, whatever its status. Cells in the Custom 1-4 and Ext 1-4 columns still edit in place.
- **Right-click** a single gallery and select **Properties...**.
- **Click** a host icon in the **File Hosts** column. The window opens with that host's row in view and briefly highlighted. Double-clicking an icon does the same.

Double-clicking a gallery no longer opens the BBCode viewer or starts an upload. Get the BBCode from the right-click menu (**View BBCode**, **Copy BBCode**), from **Ctrl+C** on the selected rows, or from the **BBCode** step of this window.

Each gallery has one window. Opening it again brings the existing window to the front. The windows are non-modal, so you can keep several open and keep working in the main window. A window updates while it's open, and it closes if you remove the gallery from the queue.

The **⋯** button at the right of the tab row opens the gallery's right-click menu for this one gallery, so the menu's actions (**Start Selected**, **Cancel Upload**, **Retry**, **Rescan for New Images**, **Rename Gallery**, **Move to tab...**, **Delete Selected** and the rest) are available from the window. Here they act on this gallery, whatever is selected in the table. **Properties...** is left out, because the window is open already.

### Overview tab

The **Overview** tab has three parts.

**Attention bar.** When something needs action, a bar at the top lists each problem: an offline or failed file host, a failed gallery, or images that are offline on the image host. The bar has one button for the fix. With one fixable problem the button is labelled with the fix, for example **Reupload to Keep2Share**. With two it reads **Fix both**, and with more, **Fix all 3**. A button for several fixes asks **Run these fixes?** first and lists each action, so one click can't start several large uploads unseen. Offline images are listed but have no fix button, because BBDrop can't reupload missing images. Click that part of the sentence, for example "3 images are offline on IMX.to", to open the **Files** tab with those images selected. The bar is hidden when nothing needs action.

**Left column.** The left column shows the gallery's details:

- The cover, captioned "cover · <filename>". When you haven't chosen one it shows the first image, captioned "first image · <filename>". For a video it shows the screenshot sheet when one exists, captioned "screenshot sheet · <filename>". With no image, the box reads **No preview**, or **No preview, the folder is missing** when the gallery's folder is gone.
- A strip of five tiles: the next four images and a **+N** tile, or up to five images. Click an image to open the **Files** tab with that file selected. Click **+N** to open the **Files** tab with nothing selected.
- A **Properties** list: **Folder**, **Added**, **Finished**, **Size**, **Avg speed**, **Template**, **Image host**, **Renamed**, **Custom 1** to **Custom 4**, **Ext 1** to **Ext 4**, and **More**. **Renamed** shows only for an IMX.to gallery with a gallery ID, as **Yes** or **Pending**. The **Folder** value shows the path with your system's separators.
- **Template**, **Image host** and the Custom and Ext fields are editable here, shown with a dashed underline. Click **Template** or **Image host** to pick from a menu. Click a Custom or Ext field to type, then press **Enter** or click away to save, or **Escape** to cancel. An empty field reads "click to add". Changing the template regenerates the BBCode of a completed gallery, as it does from the table. The image host can't change once a gallery has started uploading or has completed, and then shows as plain text with a tooltip. Custom and Ext fields that are empty and hidden in the table fold under the **More** link, for example "Custom 3–4, Ext 2–4".

**Right column.** The right column is a timeline of five steps, in the order things happen. Each step's dot shows whether it's done, needs attention, is in progress or hasn't started.

| Step | What it shows and does |
|---|---|
| **Images** | How many images have uploaded ("87 of 87 uploaded"), with progress and speed during an upload. **Start** for a gallery that hasn't started, and the error and **Retry** for one that failed. **Rescan** appears for a gallery whose scan failed. The **See files** link opens the **Files** tab, and the 📂 button (**Open folder**) opens the gallery's folder. |
| **Image host** | The host's logo, how many images are online ("87/87 online"), the gallery ID and when the images were last checked. Buttons open the gallery (**Open gallery**), copy its link (**Copy link**) and check the images now (**Check now**). |
| **File hosts** | One row for each enabled file host and for each host with an upload record for this gallery. The **+ Send to another host** link sends the gallery to a host that's switched off. See below. |
| **BBCode** | The first three lines of the BBCode and the template it was built from. **Copy** copies it, **↻** (**Regenerate**) rebuilds it from the current template, and **⤢** (**Open full**) opens the BBCode viewer. Before the gallery completes, the step says the BBCode is made once the upload finishes. |
| **Forum** | One line for each forum post: board and section, when it was posted, and its status. A post that's out of date has **Update post**, and **↗** (**Open the post**) opens it. **+ Post somewhere else** opens the forum composer. With no posts yet, the step reads **Not posted** with the gallery's forum destinations, and offers **Post** once the gallery is complete. |

The step's header counts the good hosts, for example "3 of 5 good · one archive, 398.1 MiB" ("3 parts, 398.1 MiB" for a split archive, and "not sent yet" before any upload). The 5 counts only the hosts the gallery has been sent to. Each file host row shows the host's logo, its status (**Online**, **Offline**, **Failed**, **Uploading**, **Queued**, **Not sent** or **Sent**), when it was sent and last checked, and the full download link. When a check ran after the upload but couldn't tell, the status is **Sent** and the time reads "checked ..., result unknown". A row has at most one labelled button, the fix for its state:

| State | Button |
|---|---|
| Not sent | **Upload** |
| Failed | **Retry** (the reason is shown) |
| Offline | **Reupload** (the link is struck through) |
| Uploading | none; a progress bar and a cancel button |
| Online | none; a copy button for the link |

The row's **⋯** menu shows what applies to the row's state: **Check now** (once the archive is sent), **Reupload** (for an upload that's online or not yet checked; an offline row has the **Reupload** button instead), **Copy link** and **Open link** (when there's a link), and **Show error** (when there's an error). **Check now** checks this one gallery on that host. On hosts that need the account's file list it can take a few seconds, and only one check runs at a time.

### Files tab

The **Files** tab has a toolbar, the file list and a details pane.

- **Toolbar.** **Add files** and **Remove** are on the left. Next come the selection links, "Select: all, invalid (N), offline on <host> (N)", where <host> is the gallery's image host, for example "offline on IMX.to (2)". **all** selects every file. **invalid** selects the invalid files and the failed uploads. **offline** selects the images the last check found offline. A link whose count is 0 is disabled. A summary at the right reads, for example, "87 images, 412.6 MiB, all uploaded".
- **File list.** The columns are **Name**, **Dimensions**, **Size**, **On <host>** (for example **On IMX.to**) and **Uploaded**. Each name has a small thumbnail, and the gallery's cover has a "cover" badge. **On <host>** reads **● Online**, **● Offline** or **Not checked**. **Uploaded** shows when the image uploaded, or **Pending**, **Failed** or **Invalid** when it didn't. Dimensions are in pixels, for example "4000 × 3000".
- **Details pane.** Select one file to see a preview, its name, and its **Path**, **Dimensions**, **Size**, **Image** link and **Thumbnail** link. A **Problem** row appears for an invalid file or a failed upload. Below are **Set as cover**, and three buttons: **⧉** copies the image link, **↗** opens the file, and **📂** shows it in its folder.

Changes to the file list wait until you apply them:

- **Add files** (or dropping files on the tab) marks files as new. **Remove** strikes files through.
- A pending strip with **Apply** and **Discard** appears under the toolbar while changes are waiting, for example "2 files to add, 1 to remove. Nothing changes on disk until you apply." **Discard** undoes the changes and touches nothing on disk.
- **Apply** copies the new files into the gallery folder and moves removed files to the Recycle Bin. If a drive has no Recycle Bin, BBDrop deletes nothing and tells you. Then it rescans the folder, and a completed gallery becomes incomplete when it gains images.
- Closing the window with changes waiting asks whether to **Apply**, **Discard** or **Cancel**. So does starting the upload from the window (**Start** in the **Images** step or **Start Selected** in the **⋯** menu), because the upload would send the folder as it is. If **Apply** can't apply the changes, the window shows the **Files** tab with the reason, and nothing closes or starts.

If you add a file with the same name as one already in the gallery, BBDrop asks before replacing it, and the old file goes to the Recycle Bin when you apply. In a completed gallery BBDrop doesn't replace a file that has already uploaded. You can't remove files that were already in a completed gallery, though you can remove files you've just added and haven't applied. A removal marked before the gallery completed isn't applied once it has: the file stays, and **Apply** says why. **Add files** and **Remove** are both locked while the gallery is queued or uploading.

For a video, the tab shows the video file and a **Preview screenshot sheet** button.

If the gallery's folder has moved or been deleted, the summary reads "Folder missing: <path>" ("File missing: <path>" for a video) and the tab lists the images recorded when the gallery was uploaded, with their sizes and upload times. That list is read-only: you can't add, remove, open or set a cover from it. The tab follows the folder while the window is open: if the folder goes, the tab switches to that list, and if it comes back, the tab lists the folder again (unless changes are waiting; discarding them brings it back).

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
