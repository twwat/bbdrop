"""Template loading, conditional processing, and gallery artifact generation."""

import os
import copy
import json
import re
from datetime import datetime
from typing import Optional

from src.utils.logger import log
from src.utils.paths import (
    __version__,
    get_central_store_base_path,
    get_central_storage_path,
    load_user_defaults,
)


# Valid ISO 3166-1 alpha-2 codes for [flag] tag support
VALID_FLAGS = {
    "af", "ax", "al", "dz", "as", "ad", "ao", "ai", "aq", "ag", "ar", "am",
    "aw", "au", "at", "az", "bs", "bh", "bd", "bb", "by", "be", "bz", "bj",
    "bm", "bt", "bo", "bq", "ba", "bw", "bv", "br", "io", "bn", "bg", "bf",
    "bi", "cv", "kh", "cm", "ca", "ky", "cf", "td", "cl", "cn", "cx", "cc",
    "co", "km", "cg", "cd", "ck", "cr", "ci", "hr", "cu", "cw", "cy", "cz",
    "dk", "dj", "dm", "do", "ec", "eg", "sv", "gq", "er", "ee", "sz", "et",
    "fk", "fo", "fj", "fi", "fr", "gf", "pf", "tf", "ga", "gm", "ge", "de",
    "gh", "gi", "gr", "gl", "gd", "gp", "gu", "gt", "gg", "gn", "gw", "gy",
    "ht", "hm", "va", "hn", "hk", "hu", "is", "in", "id", "ir", "iq", "ie",
    "im", "il", "it", "jm", "jp", "je", "jo", "kz", "ke", "ki", "kp", "kr",
    "kw", "kg", "la", "lv", "lb", "ls", "lr", "ly", "li", "lt", "lu", "mo",
    "mg", "mw", "my", "mv", "ml", "mt", "mh", "mq", "mr", "mu", "yt", "mx",
    "fm", "md", "mc", "mn", "me", "ms", "ma", "mz", "mm", "na", "nr", "np",
    "nl", "nc", "nz", "ni", "ne", "ng", "nu", "nf", "mk", "mp", "no", "om",
    "pk", "pw", "ps", "pa", "pg", "py", "pe", "ph", "pn", "pl", "pt", "pr",
    "qa", "re", "ro", "ru", "rw", "bl", "sh", "kn", "lc", "mf", "pm", "vc",
    "ws", "sm", "st", "sa", "sn", "rs", "sc", "sl", "sg", "sx", "sk", "si",
    "sb", "so", "za", "gs", "ss", "es", "lk", "sd", "sr", "sj", "se", "ch",
    "sy", "tw", "tj", "tz", "th", "tl", "tg", "tk", "to", "tt", "tn", "tr",
    "tm", "tc", "tv", "ug", "ua", "ae", "gb", "us", "um", "uy", "uz", "vu",
    "ve", "vn", "vg", "vi", "wf", "eh", "ye", "zm", "zw",
}



def process_flag_tags(content: str) -> str:
    def replace_flag(match):
        code = match.group(1).strip().lower()
        if code in VALID_FLAGS:
            return f"[IMG]https://flagcdn.com/43x36/{code}.png[/IMG]"
        return ""

    return re.sub(r'\[flag\](.*?)\[/flag\]', replace_flag, content, flags=re.IGNORECASE | re.DOTALL)


def get_template_path():
    """Get the template directory path (uses configured central store location)."""
    base_path = get_central_store_base_path()  # Use configured path, not hardcoded
    template_path = os.path.join(base_path, "templates")
    os.makedirs(template_path, exist_ok=True)
    return template_path

def get_default_template():
    """Get the default template content"""
    return "#folderName#\n#allImages#"


_POST_TITLE_DIRECTIVE = "#POSTTITLE:"


def parse_template_file(content: str) -> tuple[str, str]:
    """Split an optional post-title directive off the top of a template file.

    The directive must be the very first line, at column 0, in the form:
        #POSTTITLE: <title template>
    Leading whitespace disqualifies the line so indented body content that
    happens to start with the literal text isn't mistaken for a directive.
    Returns (post_title, body). If no directive is present, post_title is "".
    """
    if not content:
        return "", content or ""
    first_line, _, rest = content.partition('\n')
    if first_line.startswith(_POST_TITLE_DIRECTIVE):
        post_title = first_line[len(_POST_TITLE_DIRECTIVE):].strip()
        return post_title, rest
    return "", content


def serialize_template_file(post_title: str, body: str) -> str:
    """Inverse of parse_template_file — prepends the directive when non-empty."""
    post_title = post_title.strip()
    if post_title:
        return f"{_POST_TITLE_DIRECTIVE} {post_title}\n{body}"
    return body


def load_templates():
    """Load all available templates from the template directory"""
    template_path = get_template_path()
    templates = {}

    # Add default template
    templates["default"] = get_default_template()

    # Add Extended Example template
    templates["Extended Example"] = """#folderName#
[hr][/hr]
[center][size=4][b][color=#11c153]#folderName#[/color][/b][/size]

[size=3][b][color="#888"]#pictureCount# IMAGES • #extension# • #width#x#height# • #folderSize# [/color] [/b][/font][/size]
[/center][hr][/hr]#allImages#
[if galleryLink][b]Gallery link[/b]: #galleryLink#[else][i][size=1]Sorry, no gallery link available.[/size][/i][/if]
[if ext1]#ext1#[else]no ext1 value set[/if]
[if ext2]#ext2#[else]no ext2 value set[/if]
[if ext3]#ext3#[else]no ext3 value set[/if]
[if ext4]#ext4#[else]no ext4 value set[/if]
[if custom1]#custom1#[/if]
[if custom2]#custom2#[/if]
[if custom3]#custom3#[/if]
[if custom4]#custom4#[/if]
[if hostLinks][b]Download links:[/b]
#hostLinks#[/if]"""

    # Add Video template
    templates["Video"] = """[b]#folderName#[/b]

#screenshotSheet#

[b]Video Info[/b]
File: #filename# (#filesize#)
Duration: #duration# | Resolution: #resolution# | FPS: #fps#
Video: #videoCodec#[if audioCodec] | Audio: #audioCodec#[/if]
[if audioTracks]
[b]Audio Tracks[/b]
#audioTracks#[/if]
[if downloadLinks]
[b]Download[/b]
#downloadLinks#[/if][if hostLinks]
#hostLinks#[/if]"""

    # Load custom templates
    if os.path.exists(template_path):
        for filename in os.listdir(template_path):
            template_name = filename
            if template_name.startswith(".template"):
                template_name = template_name[10:]  # Remove ".template " prefix
            # Remove .txt extension if present
            if template_name.endswith('.template.txt'):
                template_name = template_name[:-13]
            if template_name.endswith('.txt'):
                template_name = template_name[:-4]
            if template_name:  # Skip empty names
                template_file = os.path.join(template_path, filename)
                try:
                    with open(template_file, 'r', encoding='utf-8') as f:
                        raw = f.read()
                    # Strip the optional #POSTTITLE: directive so template
                    # body consumers (editor, BBCode generator) don't see it.
                    _, body = parse_template_file(raw)
                    templates[template_name] = body
                except Exception as e:
                    log(f"Could not load template '{template_name}': {e}", level="error", category="template")

    return templates


def load_post_titles() -> dict:
    """Load the post-title directive from each custom template file.

    Returns {template_name: post_title_template}. Built-in templates aren't
    included — they have no post-title directive on disk.
    """
    template_path = get_template_path()
    titles: dict = {}
    if not os.path.isdir(template_path):
        return titles
    for filename in os.listdir(template_path):
        template_name = filename
        if template_name.startswith(".template"):
            template_name = template_name[10:]
        if template_name.endswith('.template.txt'):
            template_name = template_name[:-13]
        if template_name.endswith('.txt'):
            template_name = template_name[:-4]
        if not template_name:
            continue
        try:
            with open(os.path.join(template_path, filename), 'r', encoding='utf-8') as f:
                post_title, _ = parse_template_file(f.read())
            if post_title:
                titles[template_name] = post_title
        except Exception as e:
            log(f"Could not load post-title for '{template_name}': {e}", level="error", category="template")
    return titles

def _camel_to_snake(name):
    """Convert camelCase placeholder name to snake_case data key.

    Template placeholders use camelCase (e.g. downloadLinks, videoDetails)
    while data dicts use snake_case (e.g. download_links, video_details).
    """
    import re
    # Insert underscore before uppercase letters and lowercase the result
    return re.sub(r'(?<=[a-z0-9])([A-Z])', r'_\1', name).lower()


def process_conditionals(template_content, data):
    """Process conditional logic in templates before placeholder replacement.

    Supports two syntax forms:
    1. [if placeholder]content[/if] - shows content if placeholder value is non-empty
    2. [if placeholder=value]content[else]alternative[/if] - shows content if placeholder equals value

    Features:
    - Multiple inline conditionals on the same line
    - Nested conditionals (processed inside-out)
    - Empty lines from removed conditionals are stripped
    - Placeholder names are matched as camelCase (template) or snake_case (data)
    """
    import re

    # Process conditionals iteratively until no more found
    max_iterations = 50  # Prevent infinite loops
    iteration = 0

    while iteration < max_iterations:
        # Look for innermost conditional pattern (no nested [if] tags inside)
        # This regex matches [if...] followed by content WITHOUT another [if, then [/if]
        if_pattern = r'\[if\s+(\w+)(=([^\]]+))?\]((?:(?!\[if).)*?)\[/if\]'
        match = re.search(if_pattern, template_content, re.DOTALL)

        if not match:
            # No more conditionals found
            break

        placeholder_name = match.group(1)
        expected_value = match.group(3)  # None if no = comparison
        conditional_block = match.group(4)  # Content between [if] and [/if]

        # Get the actual value from data -- try camelCase name first,
        # then fall back to snake_case conversion so that [if downloadLinks]
        # finds data['download_links'].
        actual_value = data.get(placeholder_name, '')
        if not actual_value:
            snake_key = _camel_to_snake(placeholder_name)
            if snake_key != placeholder_name:
                actual_value = data.get(snake_key, '')

        # Check for [else] clause (only at top level, not nested)
        else_pattern = r'^(.*?)\[else\](.*?)$'
        else_match = re.match(else_pattern, conditional_block, re.DOTALL)

        if else_match:
            true_content = else_match.group(1)
            false_content = else_match.group(2)
        else:
            true_content = conditional_block
            false_content = ''

        # Determine condition
        if expected_value is not None:
            # Equality check: [if placeholder=value]
            condition_met = (str(actual_value).strip() == expected_value.strip())
        else:
            # Existence check: [if placeholder]
            condition_met = bool(str(actual_value).strip())

        # Select content based on condition
        selected_content = true_content if condition_met else false_content

        # Replace the entire conditional block with selected content
        template_content = template_content[:match.start()] + selected_content + template_content[match.end():]

        iteration += 1

    # Clean up empty lines
    lines = template_content.split('\n')
    cleaned_lines = [line for line in lines if line.strip() or line == '']  # Keep intentional blank lines

    # Remove consecutive empty lines and leading/trailing empty lines
    result_lines = []
    prev_empty = False
    for line in cleaned_lines:
        is_empty = not line.strip()
        if is_empty:
            if not prev_empty and result_lines:  # Keep one empty line
                result_lines.append(line)
            prev_empty = True
        else:
            result_lines.append(line)
            prev_empty = False

    # Remove trailing empty lines
    while result_lines and not result_lines[-1].strip():
        result_lines.pop()

    return '\n'.join(result_lines)

def apply_template(template_content, data):
    """Apply a template with data replacement"""
    # Process conditional logic first (before placeholder replacement)
    result = process_conditionals(template_content, data)

    # Process flag tags (before placeholder replacement)
    result = process_flag_tags(result)

    # Replace placeholders with actual data
    # hostLinks and allImages are expanded FIRST so that any main placeholders
    # embedded inside them (e.g. #folderSize# in a filehost bbcode_format)
    # get resolved in the second pass.
    composite_replacements = {
        '#hostLinks#': data.get('host_links', ''),
        '#allImages#': data.get('all_images', ''),
        '#cover#': data.get('cover', ''),
        '#videoDetails#': data.get('video_details', ''),
        '#screenshotSheet#': data.get('screenshot_sheet', ''),
        '#downloadLinks#': data.get('download_links', ''),
    }
    for placeholder, value in composite_replacements.items():
        result = result.replace(placeholder, str(value or ''))

    # #galleryName# falls back to #folderName# binding when not explicitly set,
    # so existing templates keep working and #galleryName# means the same thing
    # in practice until an auto-posting workflow populates gallery_title distinctly.
    gallery_name_value = data.get('gallery_name') or data.get('folder_name') or ''
    gallery_title_value = data.get('gallery_title') or gallery_name_value

    replacements = {
        '#folderName#': str(data.get('folder_name') or ''),
        '#galleryName#': str(gallery_name_value),
        '#galleryTitle#': str(gallery_title_value),
        '#width#': str(data.get('width', 0)),
        '#height#': str(data.get('height', 0)),
        '#longest#': str(data.get('longest', 0)),
        '#extension#': str(data.get('extension') or ''),
        '#pictureCount#': str(data.get('picture_count', 0)),
        '#folderSize#': str(data.get('folder_size') or ''),
        '#galleryLink#': str(data.get('gallery_link') or ''),
        '#custom1#': str(data.get('custom1') or ''),
        '#custom2#': str(data.get('custom2') or ''),
        '#custom3#': str(data.get('custom3') or ''),
        '#custom4#': str(data.get('custom4') or ''),
        '#ext1#': str(data.get('ext1') or ''),
        '#ext2#': str(data.get('ext2') or ''),
        '#ext3#': str(data.get('ext3') or ''),
        '#ext4#': str(data.get('ext4') or ''),
        '#filename#': str(data.get('filename', '')),
        '#duration#': str(data.get('duration', '')),
        '#resolution#': str(data.get('resolution', '')),
        '#fps#': str(data.get('fps', '')),
        '#bitrate#': str(data.get('bitrate', '')),
        '#videoCodec#': str(data.get('video_codec', '')),
        '#audioCodec#': str(data.get('audio_codec', '')),
        '#audioTracks#': str(data.get('audio_tracks', '')),
        '#filesize#': str(data.get('filesize', '')),
    }
    for placeholder, value in replacements.items():
        result = result.replace(placeholder, str(value or ''))

    return result

def generate_bbcode_from_template(template_name, data):
    """Generate bbcode content using a specific template"""
    templates = load_templates()

    if template_name not in templates:
        log(f"Template '{template_name}' not found, using default", level="warning", category="template")
        template_name = "default"

    template_content = templates[template_name]
    return apply_template(template_content, data)


def extract_post_title(title_template: Optional[str], body_template: Optional[str], fallback_title: str = "") -> str:
    """Extract post title from template's #POSTTITLE: directive, with fallback.

    Args:
        title_template: Explicit title template name (preferred)
        body_template: Body template name (fallback for title directive)
        fallback_title: Fallback title if no directive found (e.g., gallery name)

    Returns:
        Post title string, or fallback_title if template has no directive.
    """
    lookup_key = title_template or body_template
    if not lookup_key:
        return fallback_title

    try:
        templates = load_templates() or {}
        if lookup_key in templates:
            template_content = templates[lookup_key]
            post_title_directive, _ = parse_template_file(template_content)
            if post_title_directive:
                return post_title_directive
    except Exception:
        pass

    return fallback_title


_RECORD_TIME_FORMAT = '%Y-%m-%d %H:%M:%S'
_IMAGE_FACTS = ('width', 'height', 'size_bytes', 'uploaded_ts')


def _record_sections_ok(record) -> bool:
    """A record whose sections regeneration writes into have the expected types:
    a JSON object, dict meta/settings/stats when present, and a list of objects
    for images when present."""
    if not isinstance(record, dict):
        return False
    for key in ('meta', 'settings', 'stats'):
        if key in record and not isinstance(record[key], dict):
            return False
    images = record.get('images', [])
    return isinstance(images, list) and all(isinstance(entry, dict) for entry in images)


def _fill_missing_image_facts(images: Optional[list], db_images: Optional[list]) -> None:
    """Fill each record image's missing (0 or absent) width, height, size_bytes and
    uploaded_ts from the gallery's DB rows (``QueueStore.get_uploaded_images``),
    matching filenames case-insensitively. A real record value is never replaced."""
    by_name = {name.lower(): row for name, row in (db_images or [])}
    for entry in images or []:
        row = by_name.get((entry.get('original_filename') or '').lower())
        if not row:
            continue
        for key in _IMAGE_FACTS:
            if not entry.get(key) and row.get(key):
                entry[key] = row[key]


def save_gallery_artifacts(
    folder_path: str,
    results: dict,
    template_name: str = "default",
    store_in_uploaded: Optional[bool] = None,
    store_in_central: Optional[bool] = None,
    custom_fields: Optional[dict] = None,
    cover_bbcode: str = "",
    image_host_id: str = "",
    existing_record: Optional[dict] = None,
    db_images: Optional[list] = None,
) -> dict:
    """Save BBCode and JSON artifacts for a completed gallery.

    Parameters:
    - folder_path: path to the source image folder
    - results: the results dict returned by upload_folder (must contain keys used below)
    - template_name: which template to use for full bbcode generation
    - store_in_uploaded/store_in_central: overrides for storage locations. When None, read defaults
    - custom_fields: optional dict with custom1-4 and ext1-4 values
    - image_host_id: id of the image host the gallery was uploaded to (for example
      "imx"); written to meta.image_host so the record names its host on its own
    - existing_record: the record a regeneration loaded. When given, each location's
      record is updated in place instead of rebuilt. It starts from that location's
      own file, or from existing_record when the file is missing or isn't valid JSON.
      Only the BBCode, settings.template_name, meta.regenerated_at, file_hosts,
      cover_result and the gallery's name, title and id are written, plus the values
      still missing: images' sizes and upload times (from db_images), stats
      dimensions while 0, meta.gallery_url and meta.image_host while empty. The
      upload's own facts (finished_at, uploader_version, stats, failures, settings)
      are written by the upload save only.
    - db_images: the gallery's ``get_uploaded_images`` rows, used with existing_record

    Returns: dict with paths written: { 'uploaded': {'bbcode': str, 'json': str}, 'central': {...}}
    """
    from src.storage.gallery_management import build_gallery_filenames, generate_gallery_id

    # Determine storage preferences
    defaults = load_user_defaults()
    if store_in_uploaded is None:
        store_in_uploaded = defaults.get('store_in_uploaded', True)
    if store_in_central is None:
        store_in_central = defaults.get('store_in_central', True)

    # gallery_id resolution.
    #
    # If the upload host gave us one (IMX, Turbo, Pixhost), use it. Otherwise
    # check the database — a previously-assigned id (from migration 19's
    # backfill, or from a prior save in this session) is the stable one to
    # reuse. Only as a last resort do we mint a fresh id. Never fall back to
    # the filename stem the way old code did — that produced
    # "{name}_{name}_bbcode.txt" duplication for video items where name and
    # stem coincided.
    gallery_id = (results.get('gallery_id') or '').strip()
    if not gallery_id:
        try:
            from src.storage.database import QueueStore
            gallery_id = QueueStore().get_gallery_id(folder_path)
        except Exception:
            gallery_id = ''
    if not gallery_id:
        gallery_id = generate_gallery_id()
    # Push the resolved id back into results so callers (and the JSON
    # artifact written below) all carry the same canonical id.
    results['gallery_id'] = gallery_id

    gallery_name = results.get('gallery_name') or os.path.basename(folder_path)
    if not gallery_name:
        return {}

    # Ensure .uploaded exists if needed (for video files, use parent directory)
    base_dir = folder_path if os.path.isdir(folder_path) else os.path.dirname(folder_path)
    uploaded_subdir = os.path.join(base_dir, ".uploaded")
    if store_in_uploaded:
        os.makedirs(uploaded_subdir, exist_ok=True)

    # Build filenames
    safe_gallery_name, json_filename, bbcode_filename = build_gallery_filenames(gallery_name, gallery_id)

    # Prepare template data from results for full bbcode
    total_size = results.get('total_size', 0)
    successful_images = results.get('successful_count', len(results.get('images', [])))
    dimension_keys = ('avg_width', 'avg_height', 'max_width', 'max_height',
                      'min_width', 'min_height')
    dimensions = {key: results.get(key, 0) or 0 for key in dimension_keys}

    # Fallback: measure the folder if dimensions are missing, and keep the
    # result in the JSON stats so later regenerations don't measure again.
    if not (dimensions['avg_width'] and dimensions['avg_height']) and os.path.isdir(folder_path):
        from src.utils.sampling_utils import calculate_folder_dimensions
        calc = calculate_folder_dimensions(folder_path)
        if calc:
            dimensions = {key: calc.get(key, 0) for key in dimension_keys}
    avg_width = int(dimensions['avg_width'])
    avg_height = int(dimensions['avg_height'])

    extension = "JPG"
    try:
        # Best-effort derive the most common extension from images if present
        exts = []
        for img in results.get('images', []):
            orig = img.get('original_filename') or ''
            if orig:
                _, ext = os.path.splitext(orig)
                if ext:
                    exts.append(ext.upper().lstrip('.'))
        if exts:
            extension = max(set(exts), key=exts.count)
    except Exception:
        pass

    # All-images bbcode (space-separated)
    # Generate per-image BBCode from image_url + thumb_url if not already present
    bbcode_parts = []
    for img in results.get('images', []):
        bb = img.get('bbcode')
        if not bb:
            iu = img.get('image_url', '')
            tu = img.get('thumb_url', '')
            if iu and tu:
                bb = f"[url={iu}][img]{tu}[/img][/url]"
            elif iu:
                bb = f"[url={iu}]{iu}[/url]"
        if bb:
            bbcode_parts.append(bb)
    all_images_bbcode = "  ".join(bbcode_parts)

    # Get file host data from database
    queue_store = None
    try:
        from src.storage.database import QueueStore
        queue_store = QueueStore()
    except Exception as e:
        log(f"Failed to open queue store for artifacts: {e}", level="warning", category="artifact")

    # Get file host download links for BBCode template
    host_links = ''
    if queue_store:
        try:
            from src.utils.template_utils import get_file_host_links_for_template
            host_links = get_file_host_links_for_template(queue_store, folder_path)
        except Exception as e:
            log(f"Failed to get file host links: {e}", level="warning", category="template")

    # Build file_hosts array for JSON artifact
    file_hosts_data = []
    if queue_store:
        try:
            fh_uploads = queue_store.get_file_host_uploads(folder_path)
            for u in fh_uploads:
                if u['status'] == 'completed' and u.get('download_url'):
                    file_hosts_data.append({
                        'host': u['host_name'],
                        'download_url': u['download_url'],
                        'file_id': u.get('file_id', ''),
                        'file_name': u.get('file_name', ''),
                        'md5_hash': u.get('md5_hash', ''),
                        'file_size': u.get('file_size', 0),
                        'deduped': u.get('deduped', False),
                        'part': u.get('part_number', 0) + 1,
                        'uploaded_at': (
                            datetime.fromtimestamp(u['finished_ts']).strftime(_RECORD_TIME_FORMAT)
                            if u.get('finished_ts') else None
                        ),
                    })
        except Exception as e:
            log(f"Failed to build file_hosts artifact data: {e}", level="warning", category="artifact")

    # Get cover info from results if available (cover_result is a list of per-cover dicts)
    cover_results = results.get('cover_result', []) or []
    c_url = next((r.get('image_url', '') for r in cover_results if r.get('status') == 'success'), '')
    c_thumb = next((r.get('thumb_url', '') for r in cover_results if r.get('status') == 'success'), '')
    if not cover_bbcode:
        cover_bbcode = "\n".join(
            r['bbcode'] for r in cover_results
            if r.get('status') == 'success' and r.get('bbcode')
        )

    # Resolve the post-title template for this template (if any) before building
    # template_data, so #galleryTitle# can be populated for the body pass.
    post_title_templates = load_post_titles()
    post_title_tpl = post_title_templates.get(template_name, '')

    template_data = {
        'folder_name': gallery_name,
        'gallery_name': gallery_name,
        'width': avg_width,
        'height': avg_height,
        'longest': max(avg_width, avg_height),
        'extension': extension,
        'picture_count': successful_images,
        'folder_size': f"{total_size / (1024*1024):.1f} MB",
        'gallery_link': results.get('gallery_url', ''),
        'all_images': all_images_bbcode,
        'host_links': host_links,
        'cover': cover_bbcode,
        'cover_url': c_url,
        'cover_thumb_url': c_thumb,
        'custom1': (custom_fields or {}).get('custom1', ''),
        'custom2': (custom_fields or {}).get('custom2', ''),
        'custom3': (custom_fields or {}).get('custom3', ''),
        'custom4': (custom_fields or {}).get('custom4', ''),
        'ext1': (custom_fields or {}).get('ext1', ''),
        'ext2': (custom_fields or {}).get('ext2', ''),
        'ext3': (custom_fields or {}).get('ext3', ''),
        'ext4': (custom_fields or {}).get('ext4', '')
    }

    # Merge video metadata fields when present
    video_meta = results.get('video_metadata')
    if video_meta:
        video_streams = video_meta.get('video_streams', [])
        audio_streams = video_meta.get('audio_streams', [])

        # Build audio tracks summary
        track_lines = []
        for track in audio_streams:
            fmt = track.get('format', 'Unknown')
            ch = track.get('channels', '?')
            rate = track.get('sampling_rate', '?')
            br = track.get('bit_rate', '?')
            track_lines.append(f"{fmt}: {ch}-CH {rate}Hz {br} bps")

        # Format duration
        dur_secs = max(0, int(video_meta.get('duration') or 0))
        h, m, s = dur_secs // 3600, (dur_secs % 3600) // 60, dur_secs % 60
        duration_str = f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m}:{s:02d}"

        # Format filesize
        raw_size = video_meta.get('filesize') or 0
        if not raw_size:
            filesize_str = "Unknown"
        elif raw_size >= 1024 * 1024 * 1024:
            filesize_str = f"{raw_size / (1024**3):.2f} GB"
        elif raw_size >= 1024 * 1024:
            filesize_str = f"{raw_size / (1024**2):.1f} MB"
        else:
            filesize_str = f"{raw_size / 1024:.0f} KB"

        v_codec = video_streams[0].get('format', '') if video_streams else ''
        a_codec = audio_streams[0].get('format', '') if audio_streams else ''
        resolution = f"{video_meta.get('width', '')}x{video_meta.get('height', '')}"

        # Screenshot sheet BBCode = the uploaded sheet image's BBCode
        screenshot_bbcode = ''
        images = results.get('images', [])
        if images and results.get('media_type') == 'video':
            screenshot_bbcode = images[0].get('bbcode', '')

        # Build video_details from user template or fallback
        video_details_tpl = results.get('video_details_template', '')
        if video_details_tpl:
            video_details_text = video_details_tpl
            video_details_text = video_details_text.replace('#resolution#', resolution)
            video_details_text = video_details_text.replace('#duration#', duration_str)
            video_details_text = video_details_text.replace('#fps#', str(video_meta.get('fps', '')))
            video_details_text = video_details_text.replace('#bitrate#', str(video_meta.get('bitrate', '')))
            video_details_text = video_details_text.replace('#videoCodec#', v_codec)
            video_details_text = video_details_text.replace('#audioCodec#', a_codec)
            video_details_text = video_details_text.replace('#audioTracks#', '\n'.join(track_lines))
            video_details_text = video_details_text.replace('#filesize#', filesize_str)
            video_details_text = video_details_text.replace('#filename#', os.path.basename(folder_path))
        else:
            video_details_text = f"{resolution} | {duration_str} | {v_codec}" + (f" / {a_codec}" if a_codec else '')

        template_data.update({
            'filename': os.path.basename(folder_path),
            'duration': duration_str,
            'resolution': resolution,
            'fps': str(video_meta.get('fps', '')),
            'bitrate': str(video_meta.get('bitrate', '')),
            'video_codec': v_codec,
            'audio_codec': a_codec,
            'audio_tracks': '\n'.join(track_lines),
            'filesize': filesize_str,
            'screenshot_sheet': screenshot_bbcode,
            'video_details': video_details_text,
            'download_links': results.get('download_links', ''),
        })

    # Resolve post title using the same placeholder engine. Pre-populate
    # gallery_title to the gallery_name fallback so recursive #galleryTitle#
    # references in the title template stay bounded.
    if post_title_tpl:
        title_data = {**template_data, 'gallery_title': gallery_name}
        resolved_post_title = apply_template(post_title_tpl, title_data).strip()
    else:
        resolved_post_title = gallery_name
    template_data['gallery_title'] = resolved_post_title

    bbcode_content = generate_bbcode_from_template(template_name, template_data)

    # Compose JSON payload (align with CLI structure)
    json_payload = {
        'meta': {
            'gallery_name': gallery_name,
            'gallery_title': resolved_post_title,
            'gallery_id': gallery_id,
            'gallery_url': results.get('gallery_url', ''),
            'status': 'completed',
            'started_at': results.get('started_at') or None,
            'finished_at': datetime.now().strftime(_RECORD_TIME_FORMAT),
            'uploader_version': __version__,
            'media_type': results.get('media_type', 'image'),
            'image_host': image_host_id or '',
        },
        'settings': {
            'thumbnail_size': results.get('thumbnail_size'),
            'thumbnail_format': results.get('thumbnail_format'),
            'template_name': template_name,
            'parallel_batch_size': results.get('parallel_batch_size'),
            'video_details_template': results.get('video_details_template', ''),
        },
        'video_metadata': results.get('video_metadata') or {},
        'stats': {
            'total_images': results.get('total_images') or (successful_images + results.get('failed_count', 0)),
            'successful_count': successful_images,
            'failed_count': results.get('failed_count', 0),
            'upload_time': results.get('upload_time', 0),
            'total_size': total_size,
            'uploaded_size': results.get('uploaded_size', 0),
            **dimensions,
            'transfer_speed_mb_s': (results.get('transfer_speed', 0) / (1024*1024)) if results.get('transfer_speed', 0) else 0,
        },
        # meta.gallery_id is the gallery's id; a per-image copy was only ever
        # filled on the first image
        'images': [
            {key: value for key, value in img.items() if key != 'gallery_id'}
            for img in results.get('images', [])
        ],
        'cover_result': cover_results,
        'file_hosts': file_hosts_data,
        'failures': [
            {
                'filename': fname,
                'failed_at': datetime.now().strftime(_RECORD_TIME_FORMAT),
                'reason': reason,
            }
            for fname, reason in results.get('failed_details', [])
        ],
        'bbcode_full': bbcode_content,
    }

    regenerated_at = datetime.now().strftime(_RECORD_TIME_FORMAT)

    def record_for(json_path: str) -> dict:
        """The record to write at json_path."""
        if existing_record is None:
            return json_payload
        try:
            with open(json_path, 'r', encoding='utf-8') as jf:
                record = json.load(jf)
            if not _record_sections_ok(record):
                raise ValueError("not a record with the expected sections")
        except (OSError, ValueError):
            record = copy.deepcopy(existing_record)
        meta = record.setdefault('meta', {})
        stats = record.setdefault('stats', {})
        record['bbcode_full'] = bbcode_content
        record.setdefault('settings', {})['template_name'] = template_name
        meta['regenerated_at'] = regenerated_at
        record['file_hosts'] = file_hosts_data
        record['cover_result'] = cover_results
        meta['gallery_name'] = gallery_name
        meta['gallery_title'] = resolved_post_title
        meta['gallery_id'] = gallery_id
        if not meta.get('gallery_url'):
            meta['gallery_url'] = results.get('gallery_url', '')
        if not meta.get('image_host'):
            meta['image_host'] = image_host_id or ''
        for key, value in dimensions.items():
            if not stats.get(key):
                stats[key] = value
        _fill_missing_image_facts(record.get('images'), db_images)
        return record

    # Mirror the rendered BBCode into the database so Ctrl-C, the BBCode
    # viewer, and any future read site can resolve content via the queue
    # item's path without filename archaeology. Also persist the resolved
    # gallery_id when the row didn't previously have one (set_gallery_bbcode
    # only updates gallery_id when the existing value is empty, so a real
    # host-issued id is never clobbered). Written before the files, so a file
    # that can't be written never leaves the copied BBCode stale.
    try:
        from src.storage.database import QueueStore
        QueueStore().set_gallery_bbcode(folder_path, bbcode_content, gallery_id=gallery_id)
    except Exception as e:
        log(f"Failed to persist BBCode to database for {folder_path}: {e}",
            level="warning", category="database")

    written_paths = {}
    # Save BBCode and JSON to .uploaded
    if store_in_uploaded:
        json_path = os.path.join(uploaded_subdir, json_filename)
        record = record_for(json_path)
        with open(os.path.join(uploaded_subdir, bbcode_filename), 'w', encoding='utf-8') as f:
            f.write(bbcode_content)
        with open(json_path, 'w', encoding='utf-8') as jf:
            json.dump(record, jf, ensure_ascii=False, indent=2)
        written_paths.setdefault('uploaded', {})['bbcode'] = os.path.join(uploaded_subdir, bbcode_filename)
        written_paths.setdefault('uploaded', {})['json'] = json_path

    # Save to central location as well
    if store_in_central:
        central_path = get_central_storage_path()
        os.makedirs(central_path, exist_ok=True)
        json_path = os.path.join(central_path, json_filename)
        record = record_for(json_path)
        with open(os.path.join(central_path, bbcode_filename), 'w', encoding='utf-8') as f:
            f.write(bbcode_content)
        with open(json_path, 'w', encoding='utf-8') as jf:
            json.dump(record, jf, ensure_ascii=False, indent=2)
        written_paths.setdefault('central', {})['bbcode'] = os.path.join(central_path, bbcode_filename)
        written_paths.setdefault('central', {})['json'] = json_path

    return written_paths
