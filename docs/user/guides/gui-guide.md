# Using the Interface

A quick tour of the BBDrop window and its features.

---

## Main Window

The main window centers on the **Upload Queue**. Six dockable panels sit around it in a default arrangement called **Classic**, and you can show, hide, rearrange, float, or tab them together to fit your screen. See [Customize the layout](layout-customization.md) for the full guide.

### Upload Queue (center)

Shows all your galleries with status, progress, and settings. Right-click any gallery for actions like Properties, Copy BBCode, Retry Upload, Move to Tab, or Remove.

Key columns: Name, Status, Progress, Images, Size, Template, Image Host. Right-click the column header to show or hide over 25 available columns including custom fields, file host status, and online status.

**Double-click** a gallery to open its Properties window: one window per gallery with its cover, its values (including Custom and Ext fields whose columns are hidden), its files, and the steps from images to forum post, where you can act on each. Click a host icon in the file hosts column to open the window at that host. Cells in the Custom1-4 and Ext1-4 columns still edit in place on double-click. See [Queue Management](queue-management.md#gallery-properties-window) for what the window contains.

### Queue controls (below the queue)

| Button | What it does |
|--------|--------------|
| **Browse** | Add folders to the queue |
| **Start All** | Begin uploading all ready galleries |
| **Pause All** | Pause all active uploads |
| **Clear Completed** | Remove finished galleries from the queue |

### Quick Settings panel

Image host selector, thumbnail size and format, template selector, and shortcut buttons for host configuration, templates, link scanning, file manager, statistics, log viewer, hooks, theme toggle, and help.

### Hosts panel

Shows all available image and file hosts with their status. Right-click a host to enable, disable, or configure it. Double-click to open its configuration dialog.

### Log panel

Real-time upload messages, one line per event: who it's about (a host, `Scan` or `Queue`), a mark (`↑` started, `✓` done, `↻` retrying, `⚠` done with problems, `✗` failed), the gallery's `#` number and name, and a short note when needed. For example, `Katfile: ✗ #1555 Set name — 403 Forbidden`.

A line ending in `▸` has details: double-click it to open them underneath (the marker becomes `▾`), and again to close them. Details hold everything else, such as size, speed, link, file name and the host's full answer. Double-click a line without details to open the full Log Viewer, where selecting a row opens its details. Copying a line (Ctrl+C) copies it with its details. Each host's own log in its settings works the same way.

Filter by category or severity in **Settings → Logs**.

### Current Tab Progress, Info, and Speed panels

Three compact panels along the bottom show the active tab's overall progress, totals (galleries and images uploaded, unnamed galleries), and transfer speed (current, fastest, total transferred).

### Tabs (inside the queue)

Organize galleries into groups. Right-click the tab bar to create new tabs. **Ctrl+T** to create, **Ctrl+W** to close, double-click to rename.

---

## Gallery Status

| Status | Meaning |
|--------|---------|
| **Ready** | Scanned and ready to upload |
| **Uploading** | Currently uploading |
| **Paused** | Paused by you |
| **Completed** | Upload finished successfully |
| **Failed** | Upload failed — check the status column for the error |
| **Incomplete** | Some images uploaded, others failed |

---

## Adding Galleries

- **Drag and drop** folders or archives (ZIP, RAR, 7Z) onto the queue
- Click **Add Folder** in the toolbar
- Use the Windows Explorer right-click menu (if installed via Settings)

Multiple folders can be added at once. Archives are automatically extracted.

---

## Settings Dialog

Click **Settings** in the toolbar to open the settings dialog. Settings are organized in a sidebar:

| Section | What You'll Find |
|---------|------------------|
| **General** | Storage location, auto-start/clear, appearance (theme, font size) |
| **Image Hosts** | IMX.to and TurboImageHost — credentials, thumbnails, connection settings |
| **File Hosts** | 10 file hosts — credentials, storage monitoring, auto-upload triggers |
| **Templates** | Create and edit BBCode templates |
| **Image Scan** | Corruption checking, dimension sampling, exclusion patterns |
| **Covers** | Cover photo detection rules and upload settings |
| **Hooks** | External program hooks for gallery lifecycle events |
| **Proxy** | Proxy pools, per-host proxy assignment, Tor support |
| **Logs** | GUI and file log verbosity, retention, categories |
| **Notifications** | Per-event audio and toast notification settings |
| **Archive** | Archive format (ZIP/7Z), compression, split settings |
| **Advanced** | Power-user settings in a searchable table |

!!! tip
    Most settings have **tooltips** — hover over any setting to see a description. Some settings also have **info buttons** (ℹ) with additional context, and text fields include **placeholder text** showing expected formats or example values.

---

## Notifications

BBDrop can alert you with sound and/or toast messages when key events happen. Configure per-event settings in **Settings > Notifications**.

| Event | Default |
|---|---|
| Queue finished (all galleries done) | Sound + toast |
| Gallery failed | Sound + toast |
| File host upload failed | Sound + toast |
| Low disk space warning | Sound + toast |
| Gallery completed | Off |
| File host upload completed | Off |
| File host spin-up complete | Off |

Each event can have sound, toast, or both toggled independently. Click the browse button next to any event to select a custom WAV file.

Toast notifications appear from the system tray icon.

### Discord notifications

BBDrop can post a message to a Discord channel when an event you choose happens (for example **Gallery Failed** or **Queue Finished**), so you can check progress from your phone. It uses a Discord *webhook*, so no bot is needed.

1. In Discord, open the channel's settings and go to **Integrations > Webhooks > New Webhook**, then click **Copy Webhook URL**.
2. In BBDrop open **Settings > Notifications**, tick **Enable Discord Notifications** and paste the URL.
3. Press **Send test message** to confirm it works, tick the events you want, and save.

Discord notifications are off by default. The webhook URL is stored encrypted in your system keyring, like BBDrop's other credentials, not in the settings file. Anyone who has the URL can post to that channel, so keep it private.

#### Choosing what a message says

Every event has an **Edit…** button next to its checkbox. It opens an editor for that event's message, with buttons that insert placeholders and a preview of how the message will look in Discord. Messages use the same `#placeholder#` and `[if x]…[else]…[/if]` syntax as BBCode templates, but are written in Discord formatting (`**bold**`, `[text](link)`).

- **Reset to default** puts back the built-in message.
- **Use preset with links** (Gallery Completed and File Host Upload Completed) fills in a message with the gallery link and download links.
- **Send sample to Discord** posts the preview to your channel so you can see it for real.

To get **one post per gallery with all its links**, tick only **Gallery Completed** and choose **Use preset with links** in its editor.

| Placeholder | Available in | Value |
|---|---|---|
| `#galleryName#` | gallery and file host events | Gallery name |
| `#pictureCount#`, `#folderSize#` | Gallery Completed | Images uploaded, total size |
| `#galleryLink#` | Gallery Completed, file host events | Image host gallery link |
| `#hostLinks#` | Gallery Completed | Every finished file host link, one line per host |
| `#failedHosts#` | Gallery Completed | File hosts that failed (empty if none) |
| `#hostName#` | file host events | File host name |
| `#hostLink#` | File Host Upload Completed | That host's link(s) |
| `#error#` | Gallery Failed, File Host Upload Failed | Error message |
| `#detail#` | Queue Finished, File Host Ready, Disk Space Warning | Extra detail, if any |

The default messages contain gallery and host names but no links. Links are only sent if you add them to a message, and file paths are never sent (they are removed from error messages too). Gallery names are sent exactly as written; characters like `*` or `_` in a name will not change the formatting.

**Gallery Completed** is posted once the image upload and every file host for that gallery have finished, including hosts that failed; failed hosts are listed in `#failedHosts#`. A long message is split across several posts at line breaks, never in the middle of a link. Discord does not show preview cards for links unless you tick **Show link previews**.

---

## Disk Space Monitoring

BBDrop monitors free disk space on the drives used for its database and temporary archives.

| Level | Threshold | What Happens |
|---|---|---|
| Warning | < 2 GB free | Status bar warning, notification |
| Critical | < 512 MB free | New uploads blocked |
| Emergency | < 100 MB free | Aggressive alerts, reserve file released |

Thresholds are configurable in **Settings > Advanced**. Polling frequency increases automatically as free space decreases.

---

## File Manager

Open **Tools > File Manager** (or click the **Files** button in the quick settings panel) to browse and manage files stored on your remote file hosts.

The file manager is a non-modal dialog — you can keep it open while uploading. Switch between hosts using the dropdown at the top.

| Operation | Hosts |
|---|---|
| Browse files and folders | All hosts |
| Create folders | K2S family, RapidGator, Katfile, Filespace, FileJoker, 1fichier, Gofile (Premium) |
| Rename files and folders | K2S family, RapidGator, Katfile, Filespace, FileJoker, 1fichier, Gofile (Premium) |
| Move files | K2S family, RapidGator, Katfile, Filespace, FileJoker, 1fichier, Gofile (Premium) |
| Copy files | RapidGator (full copy); Katfile, Filespace (clone/reference); 1fichier (files only); Gofile (Premium) |
| Delete files | All hosts (Gofile: Premium only) |
| Trash / restore | RapidGator; 1fichier (deleted files go to 1fichier's Trash; restore them on 1fichier's site) |
| Remote URL upload | K2S family, RapidGator |
| File properties | Filedot (extended metadata) |

Gofile Premium file manager operations are not tested on a live Premium account yet.

See [File Manager](file-manager.md) for the full guide.

---

## Statistics

Open **Tools > Statistics** to see upload metrics:

- **General tab** — session duration, total galleries/images/bytes uploaded, average and peak speed, per-host image counts
- **Hosts tab** — per-host upload counts, success/failure breakdown, data and speeds, for image hosts and file hosts, each shown by its logo. Pick a timeframe (All Time, This Session, Today, Last 7 Days, Last 30 Days) to filter it

---

## System Tray

BBDrop minimizes to the system tray. Right-click the tray icon for quick actions. Toast notifications appear from the tray icon when enabled.

The app keeps running in the background when minimized — uploads continue uninterrupted.

---

## Tips

- **Theme toggle** — switch between dark and light modes in **Settings > General**
- **Archives** — drop ZIP, RAR, or 7Z files just like folders
- **Single instance** — opening BBDrop again adds galleries to the existing window instead of launching a second copy
- **Keyboard shortcuts** — press **Ctrl+.** to see all available shortcuts, or see [Keyboard Shortcuts](../reference/keyboard-shortcuts.md)

---

See [Queue Management](queue-management.md) for detailed queue operations and context menu actions.
