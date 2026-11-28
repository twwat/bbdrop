# BBDrop Features Documentation

**Platform:** Windows 10+ | Linux (Ubuntu 20.04+)

---

## Table of Contents

1. [Gallery Management](#gallery-management)
2. [Image Hosts](#image-hosts)
3. [Multi-Host Upload System](#multi-host-upload-system)
4. [File Manager](#file-manager)
5. [Archive & Compression](#archive--compression)
6. [BBCode Generation & Templates](#bbcode-generation--templates)
7. [File Host Integration](#file-host-integration)
8. [Template System](#template-system)
9. [Automation & Hooks](#automation--hooks)
10. [Configuration & Settings](#configuration--settings)
11. [User Interface](#user-interface)
12. [Advanced Features](#advanced-features)
13. [Database & Storage](#database--storage)
14. [Network & Performance](#network--performance)

---

## Gallery Management

### Drag & Drop Interface
**Description:** Intuitive drag-and-drop functionality for adding galleries to the upload queue.

**Features:**
- Drag image folders directly into the GUI
- Automatic folder validation (checks for image content)
- Multiple folder selection support
- Visual feedback during drag operations
- Single-instance integration (adds to existing GUI window)

**Supported Image Formats:**
- `.jpg`, `.jpeg` - JPEG images
- `.png` - PNG images
- `.gif` - GIF animations

---

### Queue Management
**Description:** Comprehensive queue system for managing multiple gallery uploads.

**Queue States (11 Total):**
- **Validating** - Initial gallery validation phase
- **Scanning** - Analyzing gallery folder for images
- **Ready** - Gallery prepared, waiting for upload
- **Queued** - In queue, waiting for available upload slot
- **Uploading** - Currently uploading
- **Paused** - Upload manually paused by user
- **Completed** - Successfully finished upload
- **Failed** - Upload failed (single attempt)
- **Upload Failed** - Failed after all retry attempts
- **Scan Failed** - Gallery scanning failed
- **Incomplete** - Partial upload with some images missing

**Batch Operations:**
- **Start All**: Begin uploading all queued galleries
- **Pause All**: Pause active uploads
- **Clear Completed**: Remove finished uploads
- **Remove Selected**: Delete galleries from queue (Delete key)
- **Copy BBCode**: Copy BBCode for selected completed galleries (Ctrl+C)

**Features:**
- Priority scheduling (galleries upload in queue order)
- Individual and overall progress tracking
- Automatic retry logic (configurable 1-10 attempts)
- Status persistence across application restarts
- Real-time status updates via PyQt signals

**Database Schema:**
```sql
CREATE TABLE galleries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  path TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL,
  tab TEXT DEFAULT 'Main',
  template TEXT DEFAULT 'Default Template',
  custom1-4 TEXT,  -- User-defined fields
  ext1-4 TEXT,     -- External app outputs
  created_at INTEGER NOT NULL,
  completed_at INTEGER,
  gallery_id TEXT,
  bbcode_path TEXT,
  artifact_path TEXT,
  retry_count INTEGER DEFAULT 0,
  error_message TEXT
);
```

---

### Tab-Based Organization
**Description:** Organize galleries across multiple tabs for better workflow management.

**Features:**
- **Create tabs**: Ctrl+T
- **Close tabs**: Ctrl+W (except Main tab)
- **Switch tabs**: Ctrl+Tab (next), Ctrl+Shift+Tab (previous)
- **Rename tabs**: Double-click tab name
- **Move galleries**: Drag-and-drop or context menu "Move to..."
- **Per-tab counts**: Shows gallery count in each tab
- **Tab persistence**: State saved across sessions

**Default Tabs:**
- **Main**: Primary upload queue
- **Archive**: Archive extraction and processing (optional)
- **File Hosts**: Multi-host uploads (optional)
- **Completed**: Finished uploads (optional)

---

### Gallery Renaming
**Description:** Flexible gallery naming with conflict detection.

**Features:**
- **F2 Shortcut**: Quick rename selected gallery
- **Unrenamed Tracking**: Dialog for galleries without custom names
- **Duplicate Detection**: Warns if gallery name already exists
- **Bulk Rename**: Rename multiple galleries with patterns
- **Auto-sanitization**: Remove invalid characters for URLs

**Unrenamed Gallery Dialog:**
- Lists all galleries using default folder names
- Batch rename with pattern matching
- Preview new names before applying
- Persistent tracking in `~/.bbdrop/unnamed_galleries.json`

---

## Image Hosts

**Description:** Upload gallery images to image hosting services. BBDrop supports three image hosts.

### IMX.to

- **Authentication:** API key or username/password session
- **Max File Size:** Unlimited
- **Thumbnail Sizes:** 100×100, 150×150, 180×180, 250×250, 300×300 px
- **Thumbnail Formats:** JPEG 70%, JPEG 90%, PNG, WebP
- **Gallery Visibility:** Public or private
- **Gallery Rename:** Automatic background renaming via RenameWorker after upload
- **Unnamed Gallery Tracking:** Lists galleries pending rename under **Tools > Unnamed Galleries**

### TurboImageHost

- **Authentication:** Optional (anonymous upload supported)
- **Max File Size:** 35 MB
- **Max Gallery Size:** 500 images
- **Thumbnail Sizes:** Variable 150–600 px slider
- **Thumbnail Formats:** Proportional or square crop
- **Content Type:** Family Safe or Adult

### Pixhost

- **Authentication:** None — fully anonymous
- **Max File Size:** 10 MB
- **Thumbnail Sizes:** Variable 150–500 px slider
- **Content Type:** Family Safe or Adult
- **Batch Finalisation:** Gallery results are returned together on completion rather than per-image

---

## Multi-Host Upload System

**Description:** Upload galleries to 10 file hosting services simultaneously.

### Supported File Hosts (10 Total)

#### 1. **Fileboom** (fboom.me)
- **Authentication:** API Key (permanent token)
- **Max File Size:** 10 GB
- **Storage:** 10 TB (premium accounts)
- **Upload Method:** Multi-step (init -> upload -> verify)
- **Connections:** Up to 2 simultaneous uploads
- **Features:**
  - File deduplication (skip if already exists)
  - Automatic MD5 hash verification
  - Resume support
  - Multi-step upload protocol

**Configuration:**
```json
{
  "name": "Fileboom",
  "auth_type": "bearer",
  "upload_init_url": "https://fboom.me/api/upload/getinfo?api_key={token}",
  "response_type": "json",
  "link_prefix": "https://fboom.me/file/"
}
```

---

#### 2. **Filedot** (filedot.to)
- **Authentication:** Session-based (username/password)
- **Session Management:** Automatic CAPTCHA solving
- **Features:**
  - CSRF protection handling
  - Session persistence
  - Cookie-based authentication
  - Visual CAPTCHA parsing via CSS position

**CAPTCHA Solving Example:**
```html
<!-- Visual CAPTCHA with CSS positioning -->
<span style="padding-left:26px">2</span>
<span style="padding-left:45px">8</span>
<span style="padding-left:67px">1</span>

<!-- Parsed as: [(26, '2'), (45, '8'), (67, '1')] -->
<!-- Sorted by position: "281" -->
```

**Workflow:**
1. Visit login page (GET request)
2. Extract CSRF tokens from hidden fields
3. Parse CAPTCHA via CSS `padding-left` positions
4. Submit login form (POST request)
5. Store session cookies for future requests

---

#### 3. **Filespace** (filespace.com)
- **Authentication:** Cookie-based sessions (`xfss` cookie)
- **Features:**
  - Simple session management
  - Automatic retry on transient failures
  - No CAPTCHA required
  - Cookie persistence across uploads

---

#### 4. **Keep2Share** (k2s.cc)
- **Authentication:** API Key (same structure as Fileboom)
- **Max File Size:** 10 GB
- **Storage:** 10 TB (premium accounts)
- **Connections:** Up to 2 simultaneous uploads
- **Features:** Identical API to Fileboom

---

#### 5. **Rapidgator** (rapidgator.net)
- **Authentication:** Token login (temporary token with 24h TTL)
- **Max File Size:** 5 GB
- **Upload Method:** Multi-step with polling
  - **Step 1**: Init upload session -> Get upload URL
  - **Step 2**: Upload file to dedicated server
  - **Step 3**: Poll for completion (10 retries @ 1s intervals)
- **Features:**
  - MD5 hash verification
  - Token caching (24-hour expiry)
  - State-based upload tracking
  - Automatic token refresh

**Token Management:**
```python
# Token cached in .bbdrop/token_cache.db
{
  "host": "rapidgator",
  "token": "abc123xyz789",
  "expiry": 1700000000,  # Unix timestamp
  "ttl": 86400,  # 24 hours in seconds
  "created_at": 1699913600
}
```

---

#### 6. **Tezfiles** (tezfiles.com)
- **Authentication:** API Key
- **Features:**
  - API key extraction from account settings
  - Simple upload protocol
  - Automatic token refresh on expiry

---

#### 7. **Katfile** (katfile.com)
- **Authentication:** API Key
- **Status:** In development
- **Features:**
  - API key-based authentication
  - Integration with upload pipeline

---

#### 8. **FileJoker** (filejoker.net)
- **Authentication:** Session login with your account email and password
- **Max File Size:** 15,240 MB (what FileJoker's upload form stated in November 2026; it may differ by account type)
- **Storage:** Read from the "Account Usage" line on your **My Files** page, so BBDrop shows the quota FileJoker reports for your account (50 GB on a free account; paid accounts not checked)
- **Connections:** Up to 2 simultaneous uploads
- **Features:**
  - Upload server and form fields read from the signed-in upload page
  - An expired session signs in again before uploading, so files never land as anonymous uploads
  - File manager and link scanning through FileJoker's web file panel
  - FileJoker's picture captcha is solved automatically when FileJoker asks for it at login, answered after a 15-second wait; a refused answer shows "captcha required" in the log

---

#### 9. **1fichier** (1fichier.com)
- **Authentication:** API key (**Account Parameters → API key** on 1fichier's site); works on free accounts
- **Max File Size:** 300 GB per file (the host's default **Max file size**). A gallery archive is split only when **Enable split archives** is on in **Settings > Archive** (**Split mode: Only when exceeding host's file size limit** splits only archives over this limit); a single file larger than the limit is split automatically
- **Upload time limit:** An upload must finish within 4 hours (1fichier's limit)
- **Storage:** Storage used and the account tier (Free, Premium, and so on); if 1fichier reports no remaining space, only storage used is shown
- **Connections:** Up to 2 simultaneous uploads
- **Features:**
  - One account check every 5 minutes (1fichier's limit); a **Test Connection** inside that time answers "Key not re-checked"
  - A rejected key stops all requests with that key until you change it or save it again in BBDrop's settings, because 1fichier temporarily bans accounts and IPs that keep sending failing requests
  - File manager: browse, rename, move, copy (files only), delete to 1fichier's Trash, new folder; works without the upload worker running
  - Link scanning against one full file list per hour (1fichier's limit)
  - Links recognised on 11 domains

---

#### 10. **Gofile** (gofile.io)
- **Authentication:** Account token from gofile.io/myprofile, entered in the API key field. Create an account from the **Create account…** button in Gofile's settings, or paste an existing token
- **Max File Size:** Gofile publishes no per-file limit
- **Items:** Free accounts hold 10,000 items (files and folders); past that, uploads are refused with a message saying so
- **Storage:** No storage bar, because Gofile reports no total. **Test Credentials** shows the account tier and the space used, and on free accounts also the item count
- **Upload:** Each upload, and each part of a split archive, gets its own folder and its own gofile.io/d/ link
- **Features:**
  - Rate limits: when Gofile asks BBDrop to slow down or blocks requests, BBDrop sends nothing to Gofile for 5 minutes; queued galleries fail with that message and can be retried afterwards. A refused token is not retried
  - Delete goes to Gofile's recycle bin if it is switched on for the account; otherwise delete is permanent
  - File manager (Premium only): browse, rename, move, copy, delete, and new folder. Free accounts see "Needs Gofile Premium". No trash or restore, and no remote upload. Not tested on a live Premium account yet
  - Link scan (Premium only): one walk of the whole account, reused for 10 minutes. Free accounts skip the scan with the info line "Gofile: Needs Gofile Premium — link scan skipped". Not tested on a live Premium account yet
  - An incomplete list from Gofile marks no gallery offline

---

### Authentication Methods

#### Method 1: API Key (Permanent Token)
**Hosts:** Fileboom, Keep2Share, Tezfiles, Katfile, 1fichier, Gofile

**Advantages:**
- No login required per session
- Permanent (doesn't expire)
- Simple one-time setup
- High security

**Setup:**
1. Log into file host account
2. Navigate to Account -> API Settings
3. Generate or copy your API key
4. Paste into BBDrop Settings -> File Hosts -> Configure
5. Click **Test Connection** to verify

**Security:**
- API keys stored in system keyring
- Encrypted at rest using Fernet symmetric encryption
- Never logged or exposed in error messages
- User-only read/write permissions

---

#### Method 2: Token Login (Username/Password -> Temporary Token)
**Hosts:** Rapidgator

**Workflow:**
1. User provides credentials in format: `username:password`
2. BBDrop performs login request to obtain token
3. Extracts authentication token from JSON response
4. Caches token with TTL (24 hours for Rapidgator)
5. Automatically refreshes token on expiration or 401/403 errors

**Token Cache:**
- **Location**: `~/.bbdrop/token_cache.db` (SQLite)
- **Schema**:
```sql
CREATE TABLE tokens (
  host TEXT PRIMARY KEY,
  token TEXT NOT NULL,
  expiry INTEGER NOT NULL,
  ttl INTEGER NOT NULL,
  created_at INTEGER NOT NULL
);
```

**Auto-Refresh Logic:**
- Check token expiry before each upload
- Refresh if expiry < 5 minutes
- Retry upload once if 401/403 received
- Re-authenticate on refresh failure

---

#### Method 3: Session-Based (Username/Password -> Cookies)
**Hosts:** Filedot, FileJoker, Filespace

**Features:**
- **Cookie Persistence**: Cookies reused across uploads
- **CAPTCHA Solving**: Visual CAPTCHAs solved using CSS position parsing
- **Token Extraction**: Session IDs extracted from upload page HTML
- **Automatic Refresh**: Expired sessions re-authenticated transparently
- **CSRF Protection**: Automatic CSRF token extraction and submission

**Login Flow:**
1. GET request to login page
2. Extract hidden fields (CSRF tokens, session IDs)
3. Parse CAPTCHA (if present) via CSS positioning
4. POST login form with credentials + CAPTCHA
5. Store session cookies (`Set-Cookie` headers)
6. Validate login success (check for error messages)
7. Extract upload session tokens from page HTML

---

### Connection Management

**Features:**
- **Global Limit**: Maximum total concurrent file host uploads (default: 3)
- **Per-Host Limit**: Maximum concurrent uploads per host (default: 2)
- **Connection Pooling**: Reuse HTTP connections across uploads
- **Semaphore-Based**: Thread-safe connection slot management
- **Dynamic Adjustment**: Update limits without restarting

**Configuration:**
```python
CONNECTION_LIMITS = {
  "global_max": 3,        # Total across all hosts
  "per_host_max": 2,      # Per individual host
  "timeout": 30,          # Request timeout (seconds)
  "retry_attempts": 3,    # Auto-retry count
  "retry_delay": 5        # Delay between retries (seconds)
}
```

**Semaphore Implementation:**
```python
# Global semaphore limits total concurrent uploads
global_semaphore = threading.Semaphore(3)

# Per-host semaphores limit per-host concurrency
host_semaphores = {
  "rapidgator": threading.Semaphore(2),
  "fileboom": threading.Semaphore(2),
  # ...
}
```

---

### Bandwidth Tracking

**Features:**
- **Real-time Speed**: Upload speed in MB/s shown in status bar
- **Total Uploaded**: Session-wide bytes uploaded across all hosts
- **Per-Host Breakdown**: Individual host bandwidth in logs
- **Thread-Safe Counter**: Atomic counter for accurate multi-threaded aggregation
- **Historical Data**: Track upload statistics over time

**Display:**
```
Status Bar: Upload 2.5 MB/s | Total: 127.3 MB / 245.8 MB | ETA: 3m 24s
```

---

### Multi-Host Download Links

**Placeholder:** `#hostLinks#`

**Description:** Automatically generate BBCode download links for all enabled file hosts.

**Example Output:**
```bbcode
[b]Download:[/b]
[url=https://fboom.me/file/abc123]Fileboom[/url] | [url=https://rapidgator.net/file/xyz789]Rapidgator[/url] | [url=https://k2s.cc/file/def456]Keep2Share[/url]
```

**Template Usage:**
```bbcode
[if hostLinks]
[b]Download Links:[/b]
#hostLinks#
[else]
[i]No file host uploads configured[/i]
[/if]
```

---

## Archive & Compression

**Description:** Advanced ZIP archive handling for gallery compression and extraction.

### ZIP Creation

**Features:**
- **Auto-compression**: Automatically create ZIP archives for upload
- **Compression Modes**:
  - **STORE** (0): No compression (0.5-2x faster, recommended for images)
  - **DEFLATE** (8): Standard compression
  - **BZIP2** (12): High compression
  - **LZMA** (14): Maximum compression
- **Temporary Files**: Auto-cleanup after upload
- **Unique Prefixes**: Prevent collisions with `bbdrop_<gallery_id>_` prefix
- **Progress Tracking**: Real-time compression progress

**Usage Example:**
```bash
# External app parameter: %z
# Automatically creates temporary ZIP, uploads, then deletes
python hooks/muh.py rapidgator "%z"
```

---

### ZIP Extraction

**Features:**
- **Supported Formats**: ZIP, RAR, 7Z, TAR, TAR.GZ, TAR.BZ2
- **Auto-detect**: Automatic format detection from file extension
- **Folder Scanning**: Scan extracted archive for image-containing folders
- **Multi-Folder Selection**: Select which folders to upload from archive
- **Validation**: Verify archive integrity before extraction
- **Progress Updates**: Track extraction progress
- **Error Handling**: Graceful handling of corrupted archives
- **Cleanup**: Automatic deletion of temporary extraction directory

**Archive Folder Selector Dialog:**
```
+-- Select Folders to Upload ---------------+
| Archive: vacation_photos.zip              |
| Extracted to: /tmp/bbdrop_extract          |
|                                           |
| Found 3 image folders:                    |
| [x] Day1_Beach (127 images)               |
| [x] Day2_City (84 images)                 |
| [x] Day3_Mountain (95 images)             |
|                                           |
|      [Select All] [Upload] [Cancel]       |
+-------------------------------------------+
```

---

### Archive Coordinator

**Component:** `src/processing/archive_coordinator.py`

**Features:**
- **Parallel Processing**: Handle multiple archives simultaneously
- **Worker Pool**: Spawn workers for compression/extraction
- **Queue Integration**: Seamless integration with upload queue
- **Status Tracking**: Real-time progress for archive operations
- **Thread-Safe**: Safe concurrent operations

**Worker Architecture:**
```
 ArchiveCoordinator
 +-- ArchiveWorker #1 (compression thread)
 +-- ArchiveWorker #2 (extraction thread)
 +-- ArchiveWorker #3 (validation thread)
```

---

## BBCode Generation & Templates

**Description:** Powerful template system for generating formatted forum posts.

### 18 Available Placeholders (Gallery Info + File Hosts + Custom Fields)

#### Gallery Information (9 placeholders)

| Placeholder | Description | Example Output |
|-------------|-------------|----------------|
| `#folderName#` | Gallery name | `Summer Vacation 2024` |
| `#pictureCount#` | Number of images | `127` |
| `#width#` | Average width (px) | `4000` |
| `#height#` | Average height (px) | `3000` |
| `#longest#` | Longest dimension (px) | `4000` |
| `#extension#` | File format (uppercase) | `JPG` |
| `#folderSize#` | Total size | `245.8 MB` |
| `#galleryLink#` | imx.to gallery URL | `https://imx.to/g/abc123` |
| `#allImages#` | BBCode for all images | `[img]...[/img]` |

#### File Host Links (1 placeholder)

| Placeholder | Description | Example Output |
|-------------|-------------|----------------|
| `#hostLinks#` | Download links | `[url=...]Fileboom[/url] \| [url=...]Rapidgator[/url]` |

#### Custom Fields (8 placeholders)

| Placeholder | Description | Use Case |
|-------------|-------------|----------|
| `#custom1#` - `#custom4#` | User-defined fields | Photographer, camera, location, license |
| `#ext1#` - `#ext4#` | External app outputs | Upload links, processing results, ratings |

**Example Usage:**
```bbcode
[center][b]#folderName#[/b][/center]

[b]Gallery Stats:[/b]
- Images: #pictureCount# (#extension# format)
- Resolution: #width#x#height# (longest: #longest#px)
- Size: #folderSize#

[if galleryLink]
[b]Gallery:[/b] [url=#galleryLink#]View on imx.to[/url]
[/if]

[if hostLinks]
[b]Download:[/b]
#hostLinks#
[/if]

#allImages#
```

---

### Conditional Logic

**Syntax:**
```bbcode
[if placeholder]Content[/if]
[if placeholder=value]Content[/if]
[if placeholder]True[else]False[/if]
```

**Examples:**

**Simple Conditional:**
```bbcode
[if galleryLink]
[b]Source:[/b] [url=#galleryLink#]View Original Gallery[/url]
[/if]
```

**Value Comparison:**
```bbcode
[if extension=PNG]
  [i]Lossless PNG format - high quality![/i]
[else]
  [i]Standard JPG format[/i]
[/if]
```

**Nested Conditionals:**
```bbcode
[if pictureCount]
  [b]Gallery contains #pictureCount# images[/b]
  [if pictureCount>100]
    [i]Large gallery - may take time to load![/i]
  [/if]
[else]
  [b]Empty gallery[/b]
[/if]
```

**File Host Links:**
```bbcode
[if hostLinks]
[b]Alternative Downloads:[/b]
#hostLinks#
[else]
[i]Direct download only (no file hosts configured)[/i]
[/if]
```

**Custom Fields:**
```bbcode
[if custom1]
[b]Photographer:[/b] #custom1#
[/if]

[if ext1]
[b]External Link:[/b] [url=#ext1#]Download ZIP[/url]
[/if]
```

---

### Template Manager

**Component:** `src/gui/dialogs/template_manager.py`
**Access:** Settings -> BBCode -> **Manage Templates**

**Features:**
- **CRUD Operations**:
  - Create new templates
  - Edit existing templates
  - Delete templates (except default)
  - Rename templates
- **Syntax Highlighting**:
  - Placeholders: Yellow background
  - Conditionals: Blue background
  - BBCode tags: Green text
  - Real-time highlighting as you type
- **Placeholder Buttons**: Click to insert at cursor position
- **Conditional Helper**: Dialog-based conditional tag builder
- **Validation**:
  - Check for invalid placeholders
  - Verify matched `[if]`/`[/if]` pairs
  - Detect orphaned `[else]` tags
  - Validate BBCode tag matching
- **Import/Export**: Share templates between installations

**Template Storage:**
```
~/.bbdrop/templates/
+-- Default Template.template.txt
+-- Detailed Example.template.txt
+-- Compact Template.template.txt
+-- My Custom Template.template.txt
```

**Built-in Templates:**
- **Default Template**: Simple gallery info with images
- **Detailed Example**: All placeholders with conditionals
- **Compact Template**: Minimal info, images only

**Keyboard Shortcuts:**
- **Ctrl+N**: New template
- **Ctrl+S**: Save template
- **Ctrl+P**: Preview BBCode
- **F5**: Refresh template list
- **Ctrl+I**: Insert placeholder dialog

---

### BBCode Viewer

**Component:** `src/gui/dialogs/bbcode_viewer.py`
**Access:** Right-click gallery -> **View BBCode**, or **View BBCode** on the **BBCode** step of the gallery's Properties window. Double-clicking a gallery no longer opens it. **Ctrl+C** on selected galleries copies their BBCode without opening it.

**Features:**
- **Syntax Highlighting**: Color-coded BBCode display
  - BBCode tags: Green (`#008000`)
  - URLs: Blue (`#0066cc`)
  - Bold text: Red (`#cc0000`)
- **One-Click Copy**: Copy entire BBCode to clipboard
- **Multi-Select**: View BBCode for multiple galleries combined
- **Template Switching**: Change template and regenerate
- **Export**: Save BBCode to text file
- **Regenerate**: Update BBCode with current template settings

**Theme Support:**
- **Dark theme**: `#1e1e1e` background, `#d4d4d4` text
- **Light theme**: `#f0f0f0` background, `#333333` text
- High contrast for readability
- Adaptive color schemes

---

## File Host Integration

**Description:** Comprehensive integration with 10 file hosting services.

### Credential Management

**Component:** `src/gui/dialogs/credential_setup.py`

**Features:**
- **System Keyring**: Secure storage using OS keyring
  - Windows: Credential Manager
  - macOS: Keychain
  - Linux: Secret Service (libsecret)
- **Encryption**: Passwords encrypted at rest using Fernet
- **Test Connection**: Validate credentials before saving
- **Account Info Display**:
  - Storage quota (used/total)
  - Premium status
  - Expiry date
  - Account email
- **Multiple Accounts**: Support multiple accounts per host

**Storage Methods:**
```python
# Method 1: System Keyring (preferred)
import keyring
keyring.set_password("bbdrop", "rapidgator", "username:password")

# Method 2: Encrypted config file (fallback)
# ~/.bbdrop/credentials.enc
from cryptography.fernet import Fernet
cipher = Fernet(key)
encrypted = cipher.encrypt(b"username:password")
```

---

### File Host Configuration Dialog

**Component:** `src/gui/dialogs/file_host_config_dialog.py`

**Per-Host Settings:**
- Enable/disable host
- Max connections (1-10)
- Retry attempts (1-10)
- Timeout (10-120 seconds)
- Custom API endpoints

**Authentication Setup:**
- API key input (Fileboom, Keep2Share, Tezfiles, Katfile, 1fichier, Gofile)
- Username/password format: `username:password`
- Token TTL configuration

**Test Connection:**
- Uploads small dummy file (1 KB)
- Verifies authentication
- Retrieves account information
- Deletes test file (if host supports it)
- Displays success/error message

**UI Example:**
```
+-- File Host Configuration ----------------+
| Host: Rapidgator [dropdown]               |
| [x] Enable this host                      |
|                                           |
| Credentials:                              |
| +---------------------------------------+ |
| | username:password                     | |
| +---------------------------------------+ |
| [Test Connection]                         |
|                                           |
| Settings:                                 |
| Max Connections: [2] [dropdown]           |
| Retry Attempts:  [3] [dropdown]           |
| Timeout:         [30] seconds             |
|                                           |
| Account Info:                             |
| Premium until: 2025-12-31                 |
| Storage: 245.8 GB / 1000 GB               |
| Email: user@example.com                   |
|                                           |
|          [Save]  [Cancel]                 |
+-------------------------------------------+
```

---

### Token Cache System

**Component:** `src/network/token_cache.py`
**Database:** `~/.bbdrop/token_cache.db` (SQLite)

**Features:**
- **Persistent Storage**: Tokens survive application restarts
- **TTL Management**: Automatic expiry tracking
- **Auto-Refresh**: Refresh tokens before expiration
- **Thread-Safe**: Concurrent access support with locks
- **Per-Host Cache**: Separate cache entries for each host
- **Cleanup**: Remove expired tokens automatically

**Schema:**
```sql
CREATE TABLE tokens (
  host TEXT PRIMARY KEY,
  token TEXT NOT NULL,
  expiry INTEGER NOT NULL,  -- Unix timestamp
  ttl INTEGER NOT NULL,     -- Time To Live in seconds
  created_at INTEGER NOT NULL
);
```

**TTL Values:**
```python
TOKEN_TTL = {
  "rapidgator": 86400,   # 24 hours
  "fileboom": 0,         # Permanent (API key)
  "keep2share": 0,       # Permanent (API key)
  "filedot": 3600,       # 1 hour (session)
  "filespace": 3600,     # 1 hour (session)
  "filejoker": 3600,     # 1 hour (session)
  "tezfiles": 0,         # Permanent (API key)
  "katfile": 0           # Permanent (API key)
}
```

**API:**
```python
class TokenCache:
    def get_token(self, host: str) -> Optional[str]
    def set_token(self, host: str, token: str, ttl: int)
    def is_expired(self, host: str) -> bool
    def refresh_token(self, host: str) -> bool
    def clear_token(self, host: str)
    def cleanup_expired()
```

---

### File Host Clients

**Component:** `src/network/file_host_client.py`

**Architecture:**

`FileHostClient` is a single concrete class that handles all 10 file hosts via configuration.
Each host's behavior (authentication method, upload protocol, endpoint URLs) is driven by
per-host config dictionaries rather than separate subclasses.

**Key Methods:**
```python
class FileHostClient:
    def authenticate(self) -> bool
    def upload_file(self, filepath: Path) -> str
    def get_account_info(self) -> dict
    def test_connection(self) -> bool
    def refresh_token(self) -> bool
    def is_authenticated(self) -> bool
```

**Upload Flow:**
```python
# 1. Authenticate (if needed)
if not client.is_authenticated():
    success = client.authenticate()
    if not success:
        raise AuthenticationError("Login failed")

# 2. Initialize upload (multi-step hosts)
upload_info = client.init_upload(
    filename="vacation.zip",
    filesize=245823412
)

# 3. Upload file
upload_url = upload_info.get("url")
response = client.upload_file(filepath, upload_url)

# 4. Poll for completion (if required)
if client.requires_polling():
    upload_id = upload_info.get("upload_id")
    status = client.poll_upload(upload_id, max_retries=10)

# 5. Extract download link
download_link = client.extract_link(response)
return download_link
```

---

## Template System

### Template Storage Format

**Location:** `~/.bbdrop/templates/*.template.txt`
**Encoding:** UTF-8
**Format:** Plain text with BBCode and placeholder syntax

**Example Template:**
```bbcode
[center][b]Gallery: #folderName#[/b][/center]

[b]Statistics:[/b]
- Images: #pictureCount# (#extension# format)
- Resolution: #width#x#height# (longest side: #longest#px)
- Total Size: #folderSize#

[if galleryLink]
[b]Gallery Link:[/b] [url=#galleryLink#]View on imx.to[/url]
[/if]

[if hostLinks]
[b]Download:[/b]
#hostLinks#
[/if]

[if custom1]
[b]Photographer:[/b] #custom1#
[/if]

[if custom2]
[b]Location:[/b] #custom2#
[/if]

[b]Images:[/b]
#allImages#
```

---

### Template Syntax Highlighting

**Features:**
- **Placeholders**: Yellow background (`#ffff00` with 30% opacity)
- **Conditionals**: Blue background (`#0066cc` with 20% opacity)
- **BBCode Tags**: Green text (`#008000`)
- **URLs**: Purple text (`#9900ff`)
- **Comments**: Gray text (`#808080`)
- **Real-time**: Updates as you type
- **Theme-Aware**: Adapts colors for dark/light themes

**Theme Support:**
```python
# Dark theme colors
DARK_THEME = {
  "placeholder": "#ffff00",
  "conditional": "#3399ff",
  "bbcode": "#00cc00",
  "url": "#cc99ff",
  "text": "#d4d4d4"
}

# Light theme colors
LIGHT_THEME = {
  "placeholder": "#ffcc00",
  "conditional": "#0066cc",
  "bbcode": "#008000",
  "url": "#9900ff",
  "text": "#333333"
}
```

---

### Template Validation

**Validation Rules:**
1. **Placeholder Check**: All placeholders must be from the 18 recognized placeholders
2. **Conditional Syntax**: Matching `[if]...[/if]` pairs
3. **Nested Conditionals**: Proper nesting (max 2 levels)
4. **Else Placement**: `[else]` only within `[if]...[/if]`
5. **BBCode Tags**: Matching opening/closing tags
6. **URL Syntax**: Valid URL structure in `[url]` tags

**Error Messages:**
```
Error Line 5: Unknown placeholder: #invalidPlaceholder#
   Valid placeholders: #folderName#, #pictureCount#, ...

Error Line 12: Unclosed conditional tag
   Found: [if pictureCount]
   Missing: [/if]

Error Line 18: Orphaned [else] tag without matching [if]

Error Line 23: Unmatched BBCode tag
   Found: [b]Bold text
   Missing: [/b]

Error Line 30: Invalid URL syntax
   Found: [url]Invalid[/url]
   Expected: [url=http://...]Text[/url]
```

---

## Automation & Hooks

**Description:** External script integration for custom workflows and automation.

### Hook System

**Component:** `src/processing/hooks_executor.py`

**Hook Types:**
- **Pre-Upload**: Execute before gallery upload starts
- **Post-Upload**: Execute after gallery upload completes
- **On-Complete**: Execute when gallery fully processed
- **On-Error**: Execute if gallery upload fails

**Features:**
- Parameter substitution (15+ parameters)
- JSON output mapping to ext1-4 fields
- Error handling with detailed logging
- Timeout control (configurable per app)
- Async execution (non-blocking)

---

### External Apps Configuration

**Access:** Settings -> External Apps

**Configuration Fields:**
- **Name**: Display name for the app
- **Command**: Executable path (python, node, etc.)
- **Arguments**: Command arguments with parameter substitution
- **Working Directory**: Execution directory
- **Capture Output**: Capture stdout/stderr
- **Execute On**: Event trigger (queued, uploading, completed, failed)
- **Timeout**: Max execution time (seconds)
- **Output Mapping**:
  - Map JSON output to ext1-4 fields
  - JSONPath syntax supported
  - Example: `$.download_link` -> ext1

**Example Configuration:**
```json
{
  "name": "Upload to Rapidgator",
  "command": "python",
  "args": ["hooks/muh.py", "rapidgator", "%z"],
  "working_directory": "/home/user/bbdrop",
  "capture_output": true,
  "execute_on": "completed",
  "timeout": 300,
  "output_mapping": {
    "ext1": "$.download_link",
    "ext2": "$.file_id",
    "ext3": "$.file_size",
    "ext4": "$.upload_time"
  }
}
```

---

### Parameter Substitution

**Available Parameters:**

| Parameter | Description | Example Value |
|-----------|-------------|---------------|
| `%N` | Gallery name | `Summer Vacation` |
| `%T` | Tab name | `Main` |
| `%p` | Gallery folder path | `/home/user/images/vacation` |
| `%C` | Image count | `127` |
| `%s` | Size in bytes | `245823412` |
| `%t` | Template name | `Detailed Example` |
| `%g` | Gallery ID (completed only) | `abc123xyz` |
| `%j` | JSON artifact path (the `.uploaded` copy, else the central copy) | `/home/user/images/vacation/.uploaded/Summer Vacation_abc123xyz.json` |
| `%b` | BBCode file path (the `.uploaded` copy, else the central copy) | `/home/user/images/vacation/.uploaded/Summer Vacation_abc123xyz_bbcode.txt` |
| `%z` | ZIP path (auto-created) | `/tmp/bbdrop_abc123_vacation.zip` |
| `%c1-%c4` | Custom field values | User-defined |
| `%e1-%e4` | Extension field values | External app outputs |

**Usage Example:**
```bash
# Upload ZIP to external host after gallery completes
python hooks/muh.py rapidgator "%z"

# Process images with metadata
python hooks/process.py --name "%N" --count %C --path "%p"

# Send notification with gallery details
curl -X POST https://api.example.com/notify \
  -H "Content-Type: application/json" \
  -d '{"gallery":"%N","count":%C,"link":"%g"}'
```

---

### Multi-Host Uploader (muh.py)

**Component:** `hooks/muh.py`
**Description:** Standalone multi-host file uploader inspired by PolyUploader.

**Supported Hosts:**
- Pixeldrain
- Litterbox
- Filedot
- Rapidgator
- Catbox
- (Extensible via JSON config)

**Features:**
- **Minimal Dependencies**: Only `requests` required
- **JSON Output**: Returns structured data for mapping
- **Auto-Cleanup**: Deletes temporary files
- **Error Handling**: Detailed error messages
- **Parameter Mapping**: Maps output to ext1-4 fields

**Usage:**
```bash
# Upload file to Rapidgator
python muh.py rapidgator /path/to/file.zip

# Upload with credentials
python muh.py rapidgator /path/to/file.zip username:password

# Upload from BBDrop hook (auto-created ZIP)
python muh.py rapidgator "%z"
```

**Example Output:**
```json
{
  "success": true,
  "host": "rapidgator",
  "download_link": "https://rapidgator.net/file/abc123",
  "file_id": "abc123",
  "file_name": "vacation.zip",
  "file_size": 245823412,
  "upload_time": 12.34,
  "expires": null
}
```

**Field Mapping in BBDrop:**
```json
{
  "ext1": "$.download_link",  // https://rapidgator.net/file/abc123
  "ext2": "$.file_id",        // abc123
  "ext3": "$.file_size",      // 245823412
  "ext4": "$.upload_time"     // 12.34
}
```

---

### Auto-ZIP Creation

**Feature:** Automatic temporary ZIP creation for external hooks
**Parameter:** `%z`

**Behavior:**
1. User configures external app with `%z` parameter
2. Gallery upload completes
3. BBDrop creates temporary ZIP:
   - Location: System temp directory
   - Name: `bbdrop_<gallery_id>_<gallery_name>.zip`
   - Compression: STORE mode (no compression, fastest)
   - Contents: All images from gallery
4. External app executes with ZIP path
5. ZIP automatically deleted after execution (success or failure)

**Benefits:**
- No manual ZIP creation
- Automatic cleanup
- Fast STORE mode compression
- Unique naming prevents collisions

---

## Configuration & Settings

**Description:** Comprehensive settings system with persistent storage.

### Settings Dialog

**Component:** `src/gui/settings_dialog.py`
**Access:** Ctrl+, or File -> Settings

**Sections** (sidebar navigation):
- **General**: Application-wide settings
  - Window behavior
  - Theme selection
  - Single-instance mode
  - System tray integration
- **Upload**: Upload behavior and retries
  - Max retry attempts (1-10)
  - Retry delay (1-60 seconds)
  - Parallel workers (1-10)
  - Thumbnail size and format
  - Gallery visibility (public/private)
- **BBCode**: Template selection and management
  - Default template
  - Auto-copy to clipboard
  - Include host links
  - Template manager
- **File Hosts**: Multi-host upload configuration
  - Enable/disable hosts
  - Credentials management
  - Connection limits
  - Test connections
- **External Apps**: Hook system configuration
  - Add/edit/delete apps
  - Parameter substitution
  - Output mapping
  - Event triggers
- **Logging**: Log level and output settings
  - Log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
  - Max log lines (100-10000)
  - Auto-scroll
  - Log file location
- **Advanced**: Database, cache, and performance
  - Database maintenance
  - Cache management
  - Performance tuning
  - Debug options

---

### Adaptive Settings Panel

**Component:** `src/gui/widgets/adaptive_settings_panel.py`

**Features:**
- **Context-Aware**: Shows/hides options based on selections
- **Dynamic Validation**: Real-time input validation
- **Tooltips**: Hover help for all settings
- **Reset Options**:
  - Per-section reset
  - Global reset to defaults
- **Search/Filter**: Filter settings by keyword
- **Collapsible Sections**: Minimize sections to save space

**Adaptive Behavior Example:**
```python
# File host settings only visible when host enabled
if fileboom_enabled:
    show(fileboom_api_key_field)
    show(fileboom_max_connections)
    show(fileboom_test_button)
else:
    hide(fileboom_api_key_field)
    hide(fileboom_max_connections)
    hide(fileboom_test_button)
```

---

### Settings Storage

**Locations:**

**Windows:**
```
Registry: HKEY_CURRENT_USER\Software\BBDropUploader\BBDropGUI
Files: %APPDATA%\BBDropUploader\
  +-- settings.ini
  +-- bbdrop.db
  +-- token_cache.db
  +-- templates/
```

**Linux:**
```
Config: ~/.config/BBDropUploader/BBDropGUI.conf
Files: ~/.bbdrop/
  +-- bbdrop.ini
  +-- bbdrop.db
  +-- token_cache.db
  +-- templates/
  +-- galleries/
```

**Stored Settings:**
```python
SETTINGS = {
  # Window
  "window/width": 1200,
  "window/height": 800,
  "window/x": 100,
  "window/y": 100,
  "window/maximized": False,
  "window/theme": "auto",  # auto, dark, light

  # Upload
  "upload/max_retries": 3,
  "upload/retry_delay": 5,
  "upload/parallel_workers": 4,
  "upload/thumbnail_size": 3,  # 250x250
  "upload/thumbnail_format": 2,  # JPEG 90%
  "upload/public_gallery": True,

  # BBCode
  "bbcode/template": "Default Template",
  "bbcode/auto_copy": True,
  "bbcode/include_host_links": True,

  # File Hosts
  "filehosts/global_max": 3,
  "filehosts/fileboom/enabled": False,
  "filehosts/fileboom/max_connections": 2,
  "filehosts/rapidgator/enabled": False,
  "filehosts/rapidgator/max_connections": 2,

  # UI
  "ui/show_tray_icon": True,
  "ui/minimize_to_tray": True,
  "ui/confirm_delete": True,
  "ui/show_splash": True,

  # Logging
  "logging/level": "INFO",
  "logging/max_lines": 1000,
  "logging/auto_scroll": True,
  "logging/show_prefix": True
}
```

---

## User Interface

**Platform:** PyQt6
**Description:** Modern, responsive GUI with dark/light theme support.

### Main Window

**Component:** `src/gui/main_window.py`

**Layout:**
```
+-- BBDrop ----------------------------------------+
| File  Edit  View  Tools  Help                |
+----------------------------------------------+
| +-- Tabs ----------------------------------+ |
| | Main(3) | Archive(0) | File Hosts(1) | + | |
| +------------------------------------------+ |
| | Gallery Queue                            | |
| | +--------------------------------------+ | |
| | | Name          | Status    | Progress | | |
| | +---------------+-----------+----------+ | |
| | | Vacation      | Done      | [#####]  | | |
| | | Birthday      | Paused    | [###..]  | | |
| | | Event Photos  | Upload    | [##...]  | | |
| | +--------------------------------------+ | |
| +------------------------------------------+ |
| +-- Quick Settings ------------------------+ |
| | Template: [Detailed Example v]           | |
| | Public: [x]  Retries: [3v]  Size: [250v] | |
| +------------------------------------------+ |
| +-- Controls ------------------------------+ |
| | [Start All] [Pause All] [Clear Done]     | |
| | [Settings]  [View BBCode] [Help]         | |
| +------------------------------------------+ |
| Status: Upload 2.5 MB/s | 127.3/245.8 MB    |
+----------------------------------------------+
```

**Features:**
- Drag & drop anywhere in window
- Resizable with minimum 800x600
- Status bar shows upload speed and progress
- Menu bar with keyboard shortcuts
- System tray icon
- Single-instance mode
- Theme-aware styling

---

### Customizable Layout

**Component:** `src/gui/layout_manager.py`

**Description:** The Upload Queue is a fixed central widget; the six surrounding panels (Quick Settings, Hosts, Log, Current Tab Progress, Info, Speed) are each wrapped in a `QDockWidget` and can be shown, hidden, rearranged, floated, or tabbed together.

**Menu actions** (under **View**):
- **Panels** submenu — toggle visibility of each dock
- **Edit Layout** — toggle between locked mode (no drag affordances) and edit mode (compact title bar with drag handle, float, and close buttons)
- **Reset Layout** — restore the Classic default arrangement

**Persistence:** Layout state is saved via `QMainWindow.saveState()` on close and restored via `restoreState()` on launch. Falls back to Classic placement silently if restore fails.

**Default placement (Classic):**
- Center: Upload Queue
- Right column: Quick Settings, Hosts, Log (stacked vertically)
- Bottom row: Current Tab Progress, Info, Speed (left to right, bottom corners owned by the bottom dock area)

See [Customize the Layout](../guides/layout-customization.md) for the user-facing guide.

---

### Keyboard Shortcuts

**Tab Management:**
- **Ctrl+T**: Create new tab
- **Ctrl+W**: Close current tab (except Main)
- **Ctrl+Tab**: Switch to next tab
- **Ctrl+Shift+Tab**: Switch to previous tab

**Gallery Management:**
- **Delete**: Remove selected galleries from queue
- **Ctrl+C**: Copy BBCode for selected galleries
- **F2**: Rename selected gallery
- **Ctrl+A**: Select all galleries
- **Ctrl+Shift+A**: Deselect all

**Application:**
- **Ctrl+,**: Open settings dialog
- **Ctrl+.**: Show keyboard shortcuts help
- **Ctrl+L**: Open log viewer
- **Ctrl+Q**: Quit application
- **Ctrl+R**: Refresh queue
- **F5**: Refresh current view

**Gallery table:**
- **Double-click** a gallery: open its Properties window (Custom1-4 and Ext1-4 cells still edit in place)
- **Click** a host icon in the File Hosts column: open the Properties window at that host

**Context Menu** (Right-click gallery):
- Properties...
- Copy BBCode
- Open gallery link
- Regenerate BBCode
- Move to tab
- View BBCode dialog
- Remove from queue
- Retry upload

---

### Themes

**Supported Themes:**
- **Auto**: System theme detection (Windows 11, modern Linux)
- **Dark**: Dark mode with `#1e1e1e` background
- **Light**: Light mode with `#f0f0f0` background

**Stylesheets:** Modular QSS system (`assets/qss/base.qss` + `assets/qss/components/*.qss` + `assets/qss/themes/*.qss`)

**Dark Theme:**
```css
QMainWindow {
  background-color: #1e1e1e;
  color: #d4d4d4;
}

QPushButton {
  background-color: #2d2d30;
  color: #ffffff;
  border: 1px solid #3e3e42;
  padding: 5px 15px;
  border-radius: 3px;
}

QPushButton:hover {
  background-color: #3e3e42;
}

QTableWidget {
  background-color: #252526;
  alternate-background-color: #2d2d30;
  gridline-color: #3e3e42;
  color: #d4d4d4;
}

QTextEdit {
  background-color: #222222;  /* Code background */
  color: #d4d4d4;
  selection-background-color: #264f78;
  border: 1px solid #3e3e42;
}
```

---

### Icon Manager

**Component:** `src/gui/icon_manager.py`

**Features:**
- **Theme-Aware**: Automatic icon selection for dark/light themes
- **SVG Support**: Vector icons scale perfectly
- **Icon Cache**: In-memory cache for performance
- **Fallback Icons**: Default icons if custom not found
- **Dynamic Loading**: Load icons on-demand
- **High-DPI Support**: Crisp icons on Retina/4K displays

**Icon Categories:**
- **Status**: queued, uploading, completed, failed, paused
- **Actions**: start, pause, stop, retry, delete, copy
- **File Hosts**: Logos for Fileboom, Rapidgator, Keep2Share, etc.
- **Navigation**: tabs, settings, help, logs

**Icon Locations:**

Since v0.7.4 icons use unified names (no `-dark`/`-light` suffix). The icon manager
handles theme adaptation at runtime.

```
assets/
+-- status_queued.png
+-- status_uploading-001.png
+-- status_uploading-002.png
+-- status_uploading-003.png
+-- status_uploading-004.png
+-- status_completed.png
+-- status_failed.png
+-- hosts/
|   +-- logo/
|       +-- fileboom-icon.png
|       +-- rapidgator-icon.png
|       +-- keep2share-icon.png
|       +-- tezfiles-icon.png
|       +-- filedot-icon.png
|       +-- filespace-icon.png
|       +-- katfile-icon.png
+-- qss/
    +-- base.qss
    +-- components/
    +-- themes/
```

**API:**
```python
from src.gui.icon_manager import get_icon_manager

icon_manager = get_icon_manager()

# Get themed icon
icon = icon_manager.get_icon("status_uploading", theme="dark")

# Get file host icon
icon = icon_manager.get_host_icon("rapidgator")

# Check if icon exists
exists = icon_manager.has_icon("custom_icon")
```

---

### Progress Tracking

**Component:** `src/gui/widgets/gallery_table.py`

**Features:**
- **Individual Progress**: Per-gallery progress bars
- **Overall Progress**: Combined progress in status bar
- **Real-time Updates**: Refresh every 100ms
- **Upload Speed**: Current MB/s and average
- **ETA Calculation**: Estimated time remaining
- **Bandwidth Usage**: Total uploaded and remaining

**Progress Display:**
```
+-- Gallery: Summer Vacation ------------------+
| Status: Uploading                            |
| Progress: [########........] 42%             |
| Images: 54 / 127                             |
| Speed: 2.5 MB/s                              |
| ETA: 3m 24s                                  |
| Uploaded: 127.3 MB / 245.8 MB                |
+----------------------------------------------+
```

**Status Bar:**
```
Upload 2.5 MB/s | Total: 127.3 MB / 245.8 MB | ETA: 3m 24s | Active: 2 | Queued: 3
```

---

### Log Viewer

**Component:** `src/gui/dialogs/log_viewer.py`
**Access:** Ctrl+L or Help -> View Logs

**Features:**
- **Real-time Logging**: Live log updates
- **Log Levels**: Filter by DEBUG, INFO, WARNING, ERROR, CRITICAL
- **Category Filter**: Filter by component (upload, file_hosts, archive, etc.)
- **Search**: Find text in logs
- **Export**: Save logs to file
- **Auto-scroll**: Automatic scroll to bottom
- **Line Limit**: Max 1000 lines (configurable)
- **Syntax Highlighting**: Color-coded log levels

**Log Levels:**
```python
LOG_LEVELS = {
  "DEBUG": logging.DEBUG,      # Detailed diagnostic info
  "INFO": logging.INFO,        # General information
  "WARNING": logging.WARNING,  # Warning messages
  "ERROR": logging.ERROR,      # Error messages
  "CRITICAL": logging.CRITICAL # Critical failures
}
```

**Color Scheme:**
- **DEBUG**: Gray
- **INFO**: White/Black (theme-dependent)
- **WARNING**: Yellow
- **ERROR**: Orange
- **CRITICAL**: Red

---

## File Manager

**Description:** In-app browser for managing files stored on remote file hosts. Accessible via **Tools > File Manager** or the **File Manager** button in the quick settings panel. Non-modal — stays open while uploads run.

**Supported Hosts:** K2S / TezFiles / FileBoom, RapidGator, Katfile, Filespace, Filedot, FileJoker, 1fichier, Gofile (Premium accounts only)

**Operations by Host:**

| Operation | K2S / Tez / FBoom | RapidGator | Katfile | Filespace | Filedot | FileJoker | 1fichier |
|---|---|---|---|---|---|---|---|
| Browse files | Yes | Yes | Yes | Yes | Yes (scraping) | Yes (scraping) | Yes |
| Create folder | Yes | Yes | Yes | Yes | — | Yes | Yes |
| Rename | Yes | Yes | Yes | Yes | — | Yes | Yes |
| Move | Yes (batch) | Yes | Yes | Yes | — | Yes | Yes |
| Copy | — | Yes | Clone | Clone | — | — | Files only |
| Delete | Yes | Yes | Yes | Yes | Yes | Yes | Yes (to Trash) |
| Trash / restore | — | Yes | — | — | — | — | Restore on 1fichier's site (30 days) |
| Remote URL upload | Yes | Yes | — | — | — | — | — |
| File properties | — | — | — | — | Yes | — | — |

**Gofile (Premium accounts only):** browse, rename, move, copy, delete, and new folder. No trash or restore in BBDrop, and no remote upload. Free accounts see "Needs Gofile Premium". Not tested on a live Premium account yet.

**Keyboard Shortcuts:**
- `Delete` — Remove selected files/folders
- `F2` — Rename
- `F5` — Refresh
- `Ctrl+C` — Copy download link
- `Backspace` — Navigate back
- `Alt+Up` — Go to parent folder

**Authentication:** Uses the same credentials as the upload workers. No separate login required.

---

## Advanced Features

### Duplicate Detection

**Component:** `src/gui/dialogs/duplicate_detection_dialogs.py`

**Detection Methods:**
- **Path Matching**: Compare gallery folder paths
- **Name Matching**: Compare gallery names
- **Hash Comparison**: MD5 hash of gallery contents (optional, slow)

**User Options:**
- **Skip**: Skip duplicate, don't add to queue
- **Replace**: Replace existing gallery with new one
- **Add Anyway**: Add as new entry (ignore duplicate)
- **Rename**: Automatically rename with suffix (e.g., `Gallery_2`)

**Configuration:**
```python
DUPLICATE_DETECTION = {
  "enabled": True,
  "check_path": True,      # Check folder path
  "check_name": True,      # Check gallery name
  "check_hash": False,     # MD5 hash (slow)
  "prompt_user": True      # Ask before action
}
```

---

### Gallery Properties Window

**Components:** `src/gui/dialogs/gallery_properties_window.py`, `src/gui/gallery_properties_controller.py`, `src/gui/widgets/gallery_properties_panel.py`, `src/gui/widgets/gallery_journey.py`, `src/gui/widgets/gallery_attention_bar.py`, `src/gui/widgets/gallery_files_panel.py`, `src/gui/widgets/gallery_widgets.py`, `src/gui/gallery_details/snapshot.py`
**Access:** Double-click a gallery row (except Custom1-4 and Ext1-4 cells, which edit in place), right-click -> **Properties...**, or click a host icon in the File Hosts column (opens at that host's row)

**Description:** One non-modal window per gallery that shows everything about it and can do everything to it. Opening a gallery that already has a window brings that window to the front. The window updates while it's open and closes when the gallery is removed from the queue. It remembers its size and position and follows the app theme.

**Tabs:** **Overview** and **Files (N)**. The **Actions ▾** button opens the gallery's right-click menu for this one gallery (**Start Selected**, **Delete Selected** and the rest act on this gallery). A status line at the bottom of the window shows the result of what you start from it.

**Overview tab:**
- **Attention bar**: Lists offline or failed file hosts, a failed gallery, offline images and a missing folder, each as a link (red when any is a failure, amber otherwise). A link scrolls to its step or row, where the row's own button does the fix. Two or more fixes add one **Fix All (N)** button, which queues them without asking. Offline images have no fix; their link opens the Files tab with those images selected.
- **Left column** (**Details**): The cover (the whole image; no box without one), a strip of five thumbnails whose **+N** tile opens the Files tab, and one fact per field: **Folder:**, **Tab:**, **Added:**, **Finished:**, **Images:**, **Size:**, **Transfer:**, **Template:**, **Image host:**, **Gallery ID:**, **Renamed:** (IMX.to galleries with an ID only: **Yes** or **No**; "—" otherwise), **Cover:**, **Custom1:** to **Custom4:** and **Ext1:** to **Ext4:**. An empty value reads "—". **Template**, **Image host** and the Custom/Ext fields are editable in place, and empty Custom and Ext fields fold under **Show Empty Fields ▾**. The image host is locked once a gallery has started uploading or has completed.
- **Right column**: Five steps in the order things happen.

| Step | Contents |
|---|---|
| **Images** | **Uploaded:** count, progress bar and **Transfer:** during an upload, an **Error:** line for a failed gallery, **Start** / **Retry Upload** / **Rescan for New Images** (scan-failed galleries), the **Open Folder** button |
| **Image host** | One row (**Host**, **Status**, **Sent**, **Checked**, **Link**): online count, **Open Gallery Link**, **Copy Link**, and **Check Online Status** in **More** |
| **File hosts** | **Archive size:** and **Parts:** fields, then one row per enabled host and per host with a record (**Host**, **Status**, **Sent**, **Checked**, **Link**): one labelled button (**Upload**, **Retry** or **Reupload**), **Cancel Upload** while uploading, a **Copy Link** button, an **Error:** line under a failed row, and a **More** menu (**Check Online Status** for sent uploads, **Reupload** for online or unchecked uploads, **Open Link**). The step also has a **Send to Another Host ▾** button |
| **BBCode** | First three lines, **Copy BBCode**, **Regenerate BBCode**, **View BBCode**; "Not made yet" before the gallery completes |
| **Forum** | One row per post (**Destination**, **Status**, **Posted**, **Link**), an **Error:** line under a failed post, **Update Stale Post** for stale posts, **Open Link**, and **Post to Forum…** (once the gallery is complete) |

**Check Online Status** in a file host row's **More** menu runs a real check of this one gallery on that host and stores the result.

**Send to Another Host ▾** lists the hosts that are switched off in **Settings**. After you confirm **Switch on <host> and upload this gallery to it?**, `FileHostController.send_after_spinup()` switches the host on and queues the upload once the host's worker reports it has started. The controller holds the send, so closing the window doesn't cancel it. A host that fails to start queues nothing, and the status bar and the window's status line say "<host> couldn't start: <error>".

**Files tab:**
- **Toolbar**: **Add Files**, **Remove**, **Select All**, **Select Invalid (N)** and **Select Offline (N)** (a select button with a count of 0 is disabled)
- **Columns**: **Name** (with a thumbnail, and "(cover)" after the cover's name), **Dimensions**, **Size**, **Status** (**Pending**, **Uploaded**, **Invalid**, **Failed**, **Added** or **Removed**), **Uploaded** (the upload time, or blank) and **On <host>** (for example **On IMX.to**: **Online**, **Offline** or **Not checked**; blank for a file not uploaded)
- **Details pane**: Preview, filename, **Path:**, **Dimensions:**, **Size:**, **Image:**, **Thumbnail:** and, for an invalid file or a failed upload, **Problem:**; **Set as Cover** and the **Copy Image Link**, **Open** and **Show in Folder** icon buttons
- Drag and drop onto the list adds files
- **Changes wait for Apply**: added files are marked new and removed files are struck through. The pending strip under the toolbar shows how many, with **Apply** and **Discard**. **Apply** copies added files in and moves removed files to the Recycle Bin (on a drive without one, nothing is deleted and BBDrop says so), then rescans the gallery. **Discard** undoes the changes. Closing with changes waiting, or starting the upload from the window, asks **Apply**, **Discard** or **Cancel**; if **Apply** can't apply them, the **Files** tab shows why.
- A file with the same name as an existing one is replaced only after you confirm, and never in a completed gallery.
- **Add Files** and **Remove** are locked while the gallery is queued or uploading. Files already in a completed gallery can't be removed (files just added and not yet applied can be).
- Videos show the video file and **Preview Screenshot Sheet**.
- A moved or missing folder: the tab shows "Folder missing: <path>" ("File missing: <path>" for a video) and lists the images recorded at upload (names, dimensions, sizes, upload times) from the database. The list is read-only. The tab follows the folder while the window is open: it switches to that list when the folder goes, and lists the folder again when it comes back with no changes waiting.

**Elsewhere:** Dropping files on a gallery's table row copies them in after you confirm and never overwrites a same-named file. It reports the files it couldn't add.

---

### Help Dialog

**Component:** `src/gui/dialogs/help_dialog.py`

**Help Tabs:**
1. **Overview**: Application introduction and quick start
2. **Keyboard Shortcuts**: All keyboard shortcuts reference
3. **BBCode Templates**: Template syntax and placeholder guide
4. **Multi-Host Upload**: File host setup and configuration
5. **Archive Support**: ZIP extraction and compression
6. **Troubleshooting**: Common issues and solutions

**Features:**
- **Markdown Rendering**: Rich text formatting with QTextBrowser
- **Emoji Support**: Windows emoji font integration
  - Windows: Segoe UI Emoji
  - Linux: Noto Color Emoji
  - macOS: Apple Color Emoji
- **Searchable**: Find topics quickly (Ctrl+F in dialog)
- **External Links**: Open documentation URLs
- **Theme Support**: Dark/light mode rendering

**Emoji Font Stack:**
```python
font = QFont()
font.setFamilies([
  "Segoe UI",           # Base font (Windows)
  "Segoe UI Emoji",     # Emoji font (Windows)
  "Noto Color Emoji",   # Emoji font (Linux)
  "Apple Color Emoji"   # Emoji font (macOS)
])
```

---

## Database & Storage

### Queue Database

**Location:** `~/.bbdrop/bbdrop.db`
**Engine:** SQLite 3
**Component:** `src/storage/database.py`

**Schema:**
```sql
CREATE TABLE galleries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  path TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL,
  tab TEXT DEFAULT 'Main',
  template TEXT DEFAULT 'Default Template',
  custom1 TEXT,
  custom2 TEXT,
  custom3 TEXT,
  custom4 TEXT,
  ext1 TEXT,
  ext2 TEXT,
  ext3 TEXT,
  ext4 TEXT,
  created_at INTEGER NOT NULL,
  completed_at INTEGER,
  gallery_id TEXT,
  bbcode_path TEXT,
  artifact_path TEXT,
  retry_count INTEGER DEFAULT 0,
  error_message TEXT
);

CREATE INDEX idx_status ON galleries(status);
CREATE INDEX idx_tab ON galleries(tab);
CREATE INDEX idx_created_at ON galleries(created_at);
CREATE INDEX idx_gallery_id ON galleries(gallery_id);
```

**Features:**
- **ACID Compliance**: Atomic, Consistent, Isolated, Durable
- **WAL Mode**: Write-Ahead Logging for better concurrency
- **Indexes**: Fast queries by status, tab, date
- **Foreign Keys**: Optional referential integrity

---

### Queue Manager

**Component:** `src/storage/queue_manager.py`

**API:**
```python
class QueueManager:
    def add_gallery(self, name: str, path: str, tab: str = "Main") -> int
    def get_gallery(self, gallery_id: int) -> dict
    def update_status(self, gallery_id: int, status: str)
    def update_custom_field(self, gallery_id: int, field: str, value: str)
    def get_galleries_by_status(self, status: str) -> List[dict]
    def get_galleries_by_tab(self, tab: str) -> List[dict]
    def remove_gallery(self, gallery_id: int)
    def clear_completed(self)
    def count_by_status(self) -> dict
    def get_all_galleries(self) -> List[dict]
```

**Thread Safety:**
- Connection pooling for concurrent access
- Row-level locking
- Transaction isolation

---

### Database Maintenance

**Features:**
- **Auto-Vacuum**: Reclaim space after deletions
- **Integrity Check**: Verify database consistency
- **Backup**: Automatic daily backups
- **Migration**: Version-based schema migrations

**Backup Location:**
```
~/.db-backups/
+-- bbdrop-2025-11-17-001.db
+-- bbdrop-2025-11-16-001.db
+-- bbdrop-2025-11-15-001.db
```

**Vacuum Schedule:**
```python
# Auto-vacuum on startup if:
# - Last vacuum > 7 days ago
# - Database size > 100 MB
# - Fragmentation > 20%
```

---

### Gallery Record (Artifact Storage)

**Location:** the gallery's `.uploaded/` folder when **Save to gallery subfolder** is on (for a video, the `.uploaded/` folder sits in the folder that holds the video), and the `galleries/` folder of central storage when **Save to central storage** is on. `galleries/` is `~/.bbdrop/galleries/` by default; central storage can also be the app folder or a custom location
**Files:** `{Gallery Name}_{GalleryID}.json` (the record) and `{Gallery Name}_{GalleryID}_bbcode.txt` (the BBCode)
**Purpose:** The record holds everything about the upload on its own, so the BBCode can be rebuilt from it without a re-upload.

**Record structure** (abridged):
```json
{
  "meta": {
    "gallery_name": "Summer Vacation",
    "gallery_title": "Summer Vacation",
    "gallery_id": "abc123xyz",
    "gallery_url": "https://imx.to/g/abc123xyz",
    "status": "completed",
    "started_at": "2026-11-20 14:02:11",
    "finished_at": "2026-11-20 14:09:48",
    "regenerated_at": "2026-11-21 09:15:03",
    "uploader_version": "0.9.12",
    "media_type": "image",
    "image_host": "imx"
  },
  "settings": {
    "thumbnail_size": 3,
    "thumbnail_format": 2,
    "template_name": "default",
    "parallel_batch_size": 4,
    "video_details_template": ""
  },
  "stats": {
    "total_images": 127,
    "successful_count": 127,
    "failed_count": 0,
    "upload_time": 457.2,
    "total_size": 245823412,
    "uploaded_size": 245823412,
    "avg_width": 4000, "avg_height": 3000,
    "max_width": 4000, "max_height": 3000,
    "min_width": 4000, "min_height": 3000,
    "transfer_speed_mb_s": 0.51
  },
  "images": [
    {
      "original_filename": "IMG_0001.jpg",
      "image_url": "https://imx.to/i/abc001",
      "thumb_url": "https://imx.to/u/t/abc001.jpg",
      "bbcode": "[url=...][img]...[/img][/url]",
      "width": 4000,
      "height": 3000,
      "size_bytes": 3200000,
      "uploaded_ts": 1763647331
    }
  ],
  "cover_result": [],
  "file_hosts": [
    {
      "host": "rapidgator",
      "download_url": "https://rapidgator.net/file/xyz789",
      "file_id": "xyz789",
      "file_name": "Summer Vacation.zip",
      "md5_hash": "9e107d9d372bb6826bd81d3542a419d6",
      "file_size": 245823412,
      "deduped": false,
      "part": 1,
      "uploaded_at": "2026-11-20 14:11:02"
    }
  ],
  "failures": [
    { "filename": "IMG_0099.jpg", "failed_at": "2026-11-20 14:05:40", "reason": "..." }
  ],
  "bbcode_full": "..."
}
```

**One field per fact, written once.** Each fact sits in one field and is written when it happens:

| Field | Written by |
|---|---|
| `meta.started_at`, `meta.finished_at`, `meta.uploader_version`, `settings.thumbnail_size`, `settings.thumbnail_format`, `settings.parallel_batch_size`, `stats`, `failures` | The upload's own save, once per upload |
| `meta.image_host` | The upload's save: the ID of the image host the gallery uploaded to (for example `imx`) |
| `images[].uploaded_ts` | The moment the image host answered with success (a Unix time) |
| `images[].width`, `images[].height`, `images[].size_bytes` | The upload's save. There is no per-image `gallery_id`; `meta.gallery_id` is the gallery's ID |
| `file_hosts[].uploaded_at` | The finish time of that file host upload, in local time |
| `settings.template_name`, `bbcode_full`, `file_hosts[]` | The upload's save, then each BBCode regeneration |
| `meta.regenerated_at` | Each BBCode regeneration |

Each upload saves its record once. An earlier second save overwrote `settings.thumbnail_size`, `settings.thumbnail_format` and the batch setting with the main window's drop-downs, which are wrong for Turbo and Pixhost uploads or after a settings change.

**Regeneration updates the record in place.** Regenerating the BBCode (a template change, a rename, a Custom or Ext field change, or **Regenerate**) starts from each copy's own file (`.uploaded/` and central) and writes only the BBCode, `settings.template_name`, `meta.regenerated_at`, `file_hosts`, `cover_result` and the gallery's name, title and ID. It keeps the upload's `finished_at`, `failures` and `uploader_version`. It also fills what is still missing: image sizes (`width`, `height`, `size_bytes`) and upload times (`uploaded_ts`) from the database, `stats` dimensions that are 0, and an empty `meta.gallery_url` or `meta.image_host`. A copy that is missing, isn't valid JSON or has sections of the wrong type starts from the record the regeneration loaded.

**Start-up size backfill.** An earlier bug left many images with a width and height of 0. At start-up, BBDrop measures those images where the folder still exists and writes the sizes to the database, then regenerates each changed completed gallery's record so both copies get the sizes. It queues a regeneration only for a completed gallery, and only while **Auto-regenerate when data changes** is on. Galleries whose folder is gone are skipped. The job marks itself done when it finishes; if you quit first, the measuring continues at the next start. The queued regenerations don't: quitting drops them, and they aren't queued again. If you quit before the records are rewritten, or auto-regenerate is off, a record gets the sizes at its next regeneration.

Records already damaged by earlier regenerations aren't repaired: the original finish time, failures and uploader version weren't kept anywhere else.

---

## Network & Performance

### HTTP Client

**Component:** `src/network/client.py`

**Features:**
- **Session Management**: Persistent HTTP sessions
- **Connection Pooling**: Reuse connections
- **Retry Logic**: Exponential backoff with jitter
- **Timeout Control**: Per-request timeout
- **Cookie Handling**: Automatic cookie management
- **User-Agent**: Configurable user-agent string
- **SSL/TLS**: Certificate validation

**Configuration:**
```python
SESSION_CONFIG = {
  "pool_connections": 10,
  "pool_maxsize": 100,
  "max_retries": 3,
  "timeout": 30,
  "keep_alive": True
}
```

---

### pycurl Integration

**Component:** `src/network/client.py` (pycurl backend)

**Features:**
- **High Performance**: 2-3x faster than requests library
- **Progress Callbacks**: Real-time upload progress
- **Multi-Part Uploads**: Efficient large file handling
- **SSL/TLS**: Secure connections with certificate validation
- **Resume Support**: Resume interrupted uploads

**Windows DLL Bundling:**
- **PyInstaller**: Automatic DLL inclusion
- **delvewheel**: Pre-built wheels with bundled dependencies
- **Build Verification**: Post-build checks ensure DLLs present

**DLLs Required:**
```
libcurl-*.dll
libssh2-*.dll
zlib-*.dll
openssl-*.dll (libssl, libcrypto)
nghttp2-*.dll
```

---

### Parallel Upload Workers

**Component:** `src/processing/upload_workers.py`

**Architecture:**
```
UploadCoordinator
+-- UploadWorker #1 (thread)
+-- UploadWorker #2 (thread)
+-- UploadWorker #3 (thread)
+-- UploadWorker #4 (thread)
```

**Features:**
- **Worker Pool**: Configurable number of workers (1-10)
- **Load Balancing**: Distribute galleries across workers
- **Thread Safety**: Thread-safe queue operations
- **Progress Aggregation**: Combine progress from all workers
- **Error Isolation**: Worker failure doesn't affect others
- **Dynamic Scaling**: Add/remove workers on demand

**Configuration:**
```python
WORKER_CONFIG = {
  "max_workers": 4,
  "queue_size": 100,
  "thread_timeout": 300,
  "restart_on_error": True
}
```

---

### Performance Optimizations

**Startup Optimization:**
- Lazy loading of GUI components
- Icon caching (pre-load frequently used icons)
- Database indexing (fast status/tab queries)
- Viewport rendering (render only visible table rows)

**Upload Optimization:**
- Batch progress updates (every 50ms, not per-image)
- Connection pooling (reuse HTTP connections)
- Token caching (avoid repeated authentication)
- Parallel processing (multiple galleries simultaneously)

**Memory Optimization:**
- Log line limit (max 1000 lines in viewer)
- Image sampling (sample 25 images for dimensions, not all)
- Database pagination (load galleries in batches)
- Icon cache limit (max 100 cached icons)
