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

The Properties window shows everything about one gallery in one place and lets you act on it: where its images went, where its archive went, the BBCode built from those links, and the forum posts made from it. Its left column lists the gallery's folder or source, tab, name, uploaded count, status, added and finished times, size, transfer speed, renamed state, template, image host, gallery ID, Custom 1-4, Ext 1-4, IMX.to online status and media type, including values for columns you've hidden in the table. Columns that only draw something, such as the order number, status icon, progress bar, cover, action and file host columns, aren't listed as values: the steps on the right cover them.

### Open it

- **Double-click** a gallery row, whatever its status. Cells in the Custom 1-4 and Ext 1-4 columns still edit in place.
- **Right-click** a single gallery and select **Properties...**.
- **Click** a host icon in the **File Hosts** column. The window opens with that host's row in view and briefly highlighted. Double-clicking an icon does the same.

Double-clicking a gallery no longer opens the BBCode viewer or starts an upload. Get the BBCode from the right-click menu (**View BBCode**, **Copy BBCode**), from **Ctrl+C** on the selected rows, or from the **BBCode** step of this window.

Each gallery has one window. Opening it again brings the existing window to the front. The windows are non-modal, so you can keep several open and keep working in the main window. A window updates while it's open, and it closes if you remove the gallery from the queue.

The **⋯** button at the right of the tab row opens the gallery's right-click menu for this one gallery, so the menu's actions (**Start Selected**, **Cancel Upload**, **Retry**, **Rescan for New Images**, **Rename Gallery**, **Move to tab...**, **Delete Selected** and the rest) are available from the window. Here they act on this gallery, whatever is selected in the table. **Properties...** is left out, because the window is open already.

### Overview tab

The **Overview** tab has three parts.

**Attention bar.** When something needs action, a bar at the top lists each problem: an offline or failed file host, a failed gallery, an out-of-date forum post, or images that are offline on the image host. The bar has one button for the fix. With one fixable problem the button is labelled with the fix, for example **Reupload to Keep2Share**. With several, it reads **Fix 3**. **Fix 3** asks first and lists each action, including the archive size for a reupload, so one click can't start several large uploads unseen. Offline images are listed but have no fix button, because BBDrop can't reupload missing images. The **Show offline images** link opens the **Files** tab with those images selected. The bar is hidden when nothing needs action.

**Left column.** The left column shows the gallery's details:

- The cover, labelled **Cover**. When you haven't chosen one it shows the first image, labelled **First image**. For a video it shows the **Screenshot sheet** when one exists.
- A strip of thumbnails. The **+N** tile at the end opens the **Files** tab.
- The values listed above, labelled with the column's header. **Template**, **Image host** and the Custom and Ext fields are editable here. Changing the template regenerates the BBCode of a completed gallery, as it does from the table. The image host can't change once a gallery has started uploading or has completed. Custom and Ext fields that are empty and hidden in the table collapse under **More fields**.

**Right column.** The right column is a timeline of five steps, in the order things happen. Each step's dot shows whether it's done, needs attention, is in progress or hasn't started.

| Step | What it shows and does |
|---|---|
| **Images** | How many images have uploaded. Shows progress during an upload, **Start** for a gallery that hasn't started, and the error and **Retry** for one that failed. **Rescan** appears for a gallery whose scan failed. **See files** opens the **Files** tab, and **Folder** opens the gallery's folder. |
| **Image host** | The host's logo, how many images are online and when they were last checked, the gallery ID, and for IMX.to whether the gallery is renamed. Buttons open the gallery, copy its link and check the images now. |
| **File hosts** | One row for each file host that has an upload record for this gallery or is enabled. See below. |
| **BBCode** | The first lines of the BBCode and the template it was built from. **Copy** copies it, the regenerate button rebuilds it from the current template, and the full-view button opens the BBCode viewer. Before the gallery completes, the step says the BBCode is made once the upload finishes. |
| **Forum** | One line for each forum post: where it went, when, and its status. A post that's out of date has **Update post**. **+ Post somewhere else** opens the forum composer. With no posts yet, the step lists the gallery's forum destinations and offers **Post**. |

Each file host row shows the host's logo, its status (**Online**, **Offline**, **Failed**, **Uploading**, **Queued**, **Not sent** or **Sent, not checked**), when it was sent and last checked, and the full download link. When a check ran after the upload but couldn't tell, the status is **Sent** and the time reads "checked ..., result unknown". A row has at most one labelled button, the fix for its state:

| State | Button |
|---|---|
| Not sent | **Upload** |
| Failed | **Retry** (the reason is shown) |
| Offline | **Reupload** (the link is struck through) |
| Uploading | none; a progress bar and a cancel button |
| Online | none; a copy button for the link |

The row's **⋯** menu shows what applies to the row's state: **Check now** (once the archive is sent), **Reupload** (for an upload that's online or not yet checked; an offline row has the **Reupload** button instead), **Copy link** and **Open link** (when there's a link), and **Show error** (when there's an error). **Check now** checks this one gallery on that host. On hosts that need the account's file list it can take a few seconds, and only one check runs at a time.

### Files tab

The **Files** tab lists the gallery's files with their dimensions, size, whether each is online on the image host, and whether it uploaded. Select a file to see a preview, its full path, and its image and thumbnail links. From there you can set it as the cover, copy its link, open it, or show it in its folder. **Select All**, **Select Invalid** and **Select Offline** (images the last check found offline) help with bulk changes.

Changes to the file list wait until you apply them:

- **Add Files...** (or dropping files on the tab) marks files as new. **Remove Selected** strikes files through.
- An **Apply** and **Discard** bar appears while changes are waiting. **Discard** undoes them and touches nothing on disk.
- **Apply** copies the new files into the gallery folder and moves removed files to the Recycle Bin. If a drive has no Recycle Bin, BBDrop deletes nothing and tells you. Then it rescans the folder, and a completed gallery becomes incomplete when it gains images.
- Closing the window with changes waiting asks whether to **Apply**, **Discard** or **Cancel**. So does starting the upload from the window (**Start** in the **Images** step or **Start Selected** in the **⋯** menu), because the upload would send the folder as it is. If **Apply** can't apply the changes, the window shows the **Files** tab with the reason, and nothing closes or starts.

If you add a file with the same name as one already in the gallery, BBDrop asks before replacing it, and the old file goes to the Recycle Bin when you apply. In a completed gallery BBDrop doesn't replace a file that has already uploaded. You can't remove files that were already in a completed gallery, though you can remove files you've just added and haven't applied. A removal marked before the gallery completed isn't applied once it has: the file stays, and **Apply** says why. **Add Files...** and **Remove Selected** are both locked while the gallery is queued or uploading.

For a video, the tab shows the video file and a **Preview screenshot sheet** button.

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
