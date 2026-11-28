# File Hosts

For image host setup, see [Image Hosts](image-hosts.md).

File hosts let you distribute compressed archives of your galleries for download. When enabled, BBDrop automatically creates a ZIP or 7Z archive and uploads it to each active file host.

## Available Hosts

Ten file hosts are available: **RapidGator**, **FileBoom**, **Keep2Share**, **TezFiles**, **Filedot**, **FileJoker**, **Filespace**, **KatFile**, **1fichier**, and **Gofile**. All require credentials. 1fichier uses an API key instead of a username and password.

## Setting Up a File Host

Open the configuration dialog for any file host by:

- Right-clicking it in the Upload Workers table and selecting **Configure Host**
- Double-clicking it in the Upload Workers table
- Clicking **File Hosts** in the quick settings panel
- Going to **Settings > File Hosts**

### Credentials

Enter your username and password for the host. Credentials are encrypted and stored in your operating system's keyring. Click **Test Connection** to verify — it runs four checks:

1. **Credentials** — Can authenticate with the host
2. **User info** — Can retrieve account information
3. **Upload test** — Can upload a small test file
4. **Delete test** — Can delete the test file

### Setting up 1fichier

1fichier uses an API key, and the key works on free accounts.

1. On 1fichier's site, open **Account Parameters** and copy your **API key**.
2. In BBDrop, open the 1fichier configuration dialog.
3. Paste the key into the API key field.
4. Click **Test Connection**.

BBDrop stores the key encrypted in your operating system's keyring, like the API keys of the other hosts. The file manager and the link scan work without the 1fichier upload worker running.

If the test succeeds, BBDrop shows your account tier (Free, Premium, and so on) and the storage you use. If 1fichier reports no remaining space, BBDrop shows only the storage used.

1fichier allows one account check every 5 minutes. If you click **Test Connection** again inside that time, BBDrop answers "Key not re-checked — 1fichier allows one account check every 5 minutes (next at HH:MM)".

If 1fichier rejects the key, BBDrop shows "API key rejected — check it in 1fichier's Account Parameters". BBDrop then makes no further requests with that key until you change it or save it again in BBDrop's settings. This protects your account, because 1fichier temporarily bans accounts and IP addresses that keep sending failing requests.

1fichier limits each file to 300 GB, which is the host's default **Max file size**. BBDrop splits a gallery archive only when you turn on **Enable split archives** in **Settings > Archive**. To split only archives that exceed the host's limit, set **Split mode** to **Only when exceeding host's file size limit**. A single file larger than the host's **Max file size** is split automatically, whatever the split setting. An upload must finish within 4 hours, which is 1fichier's limit.

### Setting up Gofile

Gofile uses an account token, which goes in the API key field. For how to get a token, or how to create a Gofile account from BBDrop, see [Set up Gofile](../tutorials/file-host-setup.md#set-up-gofile).

Each upload, and each part of a split archive, gets its own folder and its own gofile.io/d/ link. Free accounts hold 10,000 items (files and folders). When the account is full, Gofile refuses uploads, and BBDrop shows a message that says so. Gofile publishes no per-file size limit.

When Gofile asks BBDrop to slow down or blocks its requests, BBDrop sends nothing to Gofile for 5 minutes. Galleries queued for Gofile in that time fail with that message, so retry them afterwards. A refused token is not retried. Fix the token in Gofile's settings instead.

### Storage Monitoring

The configuration dialog shows a storage bar with used and available space. This updates automatically when the host is active.

Gofile reports no total, so BBDrop shows no storage bar for Gofile. Its **Test Credentials** result shows the account tier and the space used. On a free account, it also shows the item count.

## Seeing and Fixing a Gallery's File Host Uploads

The **File Hosts** column in the queue shows one icon for each host that has an upload record for the gallery or is enabled. Click an icon to open the gallery's Properties window at that host's row. Double-clicking an icon does the same. The window's **File hosts** step shows one row for each enabled host, and for each host with an upload record, in the columns **Host**, **Status**, **Sent**, **Checked** and **Link** (the full download link). Each row has at most one labelled button for its state:

- **Upload** — the host has no upload yet
- **Retry** — the upload failed (the row shows the reason on an **Error:** line)
- **Reupload** — the host reports the upload as offline

A row's **More** menu shows what applies to its state: **Check Online Status** checks this one gallery on that host (once it's sent), **Reupload** (for online or not-yet-checked uploads) and **Open Link** (when there's a link). A row with a link also has a **Copy Link** button. When a host fails or reports an upload offline, the window's attention bar links to its row, where the row's own button does the fix. If two or more hosts need fixing, the bar's **Fix All (N)** button queues every fix without asking. See [Queue Management](queue-management.md#gallery-properties-window) for the whole window.

### Sending a gallery to another host

The step's **Send to Another Host ▾** button lists the hosts you've switched off in **Settings**. Pick one and confirm **Switch on <host> and upload this gallery to it?**. BBDrop switches the host on, as **Settings** does, and queues the gallery's upload once the host's worker has started. Closing the window doesn't cancel it. If the host can't start, BBDrop queues nothing and the status bar and the window's status line say "<host> couldn't start: <error>".

Right-click an icon in the column for **Copy Link**, **Check Online Status** and **Reupload to** the host.

## Auto-Upload Triggers

Each file host has an **Auto-Upload Trigger** setting that controls when archive uploads start:

- **On Started** — Upload archive as soon as the gallery starts uploading images
- **On Completed** — Upload archive only after all images are uploaded successfully
- **Manual** — Only upload when manually triggered

## Archive Settings

Configure archive format and compression in **Settings > Archive**:

### Format

- **ZIP** — Universal compatibility. Compression options: Store (no compression), Deflate (default), LZMA, BZip2
- **7-Zip** — Better compression ratios. Compression options: Copy (no compression), LZMA2 (default), LZMA, Deflate, BZip2

### Split Archives

For large galleries, enable split archives to break them into multiple parts:

- **Enable split archives** — Toggle on/off
- **Split size** — 100 MiB to 4,095 MiB per part

Split archives are named `gallery_name.zip.001`, `gallery_name.zip.002`, etc.

!!! note
    ZIP splitting uses a built-in pure Python implementation and works everywhere. 7Z splitting requires the 7-Zip CLI to be installed on your system.

## Per-Host Settings

Each file host has its own connection settings:

- **Max retries** — Retry attempts on failure
- **Max connections** — Concurrent uploads to this host
- **Max file size** — Largest file the host accepts
- **Inactivity timeout** — Seconds before a stalled upload is considered failed
- **Max upload time** — Maximum time allowed per upload
- **BBCode format** — Template for how download links appear in your BBCode output (uses `#link#`, `#hostName#`, `#partLabel#`, `#partNumber#`, `#partCount#` placeholders)
- **Proxy** — Per-host proxy selection

## Host Metrics

Each file host tracks the same set of metrics as image hosts (uploaded bytes, file count, speed, success rate) across Session, Today, and All Time periods. View them in the host configuration dialog or as columns in the Upload Workers table.
