"""Shared format definitions, parameter schemas, and presets for ConvertOS."""

FORMAT_DEFINITIONS = [
    {
        "id": "webp",
        "label": "WebP",
        "extension": "webp",
        "mimeType": "image/webp",
        "tagline": "Best for Web",
        "description": "Modern web standard with crisp quality, transparency, and 30–50% smaller files.",
        "supportsAlpha": True,
        "supportsLossless": True,
        "badge": "Popular",
    },
    {
        "id": "avif",
        "label": "AVIF",
        "extension": "avif",
        "mimeType": "image/avif",
        "tagline": "Smallest Size",
        "description": "Next-generation AV1 compression delivering ultra-compact files with rich fidelity.",
        "supportsAlpha": True,
        "supportsLossless": False,
        "badge": "Next-Gen",
    },
    {
        "id": "heic",
        "label": "HEIC",
        "extension": "heic",
        "mimeType": "image/heic",
        "tagline": "Apple Native",
        "description": "Apple ecosystem high-efficiency format powered natively by macOS CoreGraphics.",
        "supportsAlpha": True,
        "supportsLossless": False,
        "badge": "Apple",
    },
    {
        "id": "jpeg",
        "label": "JPEG",
        "extension": "jpg",
        "mimeType": "image/jpeg",
        "tagline": "Universal",
        "description": "Supported everywhere. Optimized with progressive scan and subsampling controls.",
        "supportsAlpha": False,
        "supportsLossless": False,
    },
    {
        "id": "png",
        "label": "PNG",
        "extension": "png",
        "mimeType": "image/png",
        "tagline": "Lossless Clarity",
        "description": "Pixel-perfect lossless clarity for UI, screenshots, transparency, or 8-bit palette.",
        "supportsAlpha": True,
        "supportsLossless": True,
    },
    {
        "id": "tiff",
        "label": "TIFF",
        "extension": "tiff",
        "mimeType": "image/tiff",
        "tagline": "Print & Studio",
        "description": "Archival and print-ready format supporting LZW, Deflate, PackBits, and raw codecs.",
        "supportsAlpha": True,
        "supportsLossless": True,
    },
    {
        "id": "gif",
        "label": "GIF",
        "extension": "gif",
        "mimeType": "image/gif",
        "tagline": "Indexed Color",
        "description": "Classic web graphic format with customizable color palette depth and dithering.",
        "supportsAlpha": True,
        "supportsLossless": False,
    },
    {
        "id": "bmp",
        "label": "BMP",
        "extension": "bmp",
        "mimeType": "image/bmp",
        "tagline": "Raw Bitmap",
        "description": "Uncompressed 24-bit or 32-bit bitmap with zero compression artifacts.",
        "supportsAlpha": True,
        "supportsLossless": True,
    },
    {
        "id": "ico",
        "label": "ICO",
        "extension": "ico",
        "mimeType": "image/x-icon",
        "tagline": "App & Favicon",
        "description": "Single or multi-resolution icon container ready for websites and desktop apps.",
        "supportsAlpha": True,
        "supportsLossless": True,
    },
    {
        "id": "pdf",
        "label": "PDF",
        "extension": "pdf",
        "mimeType": "application/pdf",
        "tagline": "Document Ready",
        "description": "Clean printable PDF page with configurable DPI resolution.",
        "supportsAlpha": False,
        "supportsLossless": False,
    },
]

FORMAT_MAP = {f["id"]: f for f in FORMAT_DEFINITIONS}

RESOLUTION_PRESETS = [
    {"id": "4k", "label": "4K UHD", "sublabel": "3840 × 2160", "width": 3840, "height": 2160},
    {"id": "1440p", "label": "2K QHD", "sublabel": "2560 × 1440", "width": 2560, "height": 1440},
    {"id": "1080p", "label": "Full HD", "sublabel": "1920 × 1080", "width": 1920, "height": 1080},
    {"id": "720p", "label": "HD / YouTube", "sublabel": "1280 × 720", "width": 1280, "height": 720},
    {"id": "square-1080", "label": "IG Square", "sublabel": "1080 × 1080", "width": 1080, "height": 1080},
    {"id": "ig-portrait", "label": "IG Portrait", "sublabel": "1080 × 1350", "width": 1080, "height": 1350},
    {"id": "story-reels", "label": "Story / Reels", "sublabel": "1080 × 1920", "width": 1080, "height": 1920},
    {"id": "linkedin-banner", "label": "LinkedIn", "sublabel": "1584 × 396", "width": 1584, "height": 396},
    {"id": "thumb-512", "label": "Card", "sublabel": "512 × 512", "width": 512, "height": 512},
    {"id": "avatar-256", "label": "Avatar", "sublabel": "256 × 256", "width": 256, "height": 256},
]

RESOLUTION_MAP = {p["id"]: p for p in RESOLUTION_PRESETS}

DEFAULT_OPTIONS = {
    "format": "webp",
    # Format-specific
    "quality": 85,
    "targetSizeKb": 0,  # 0 = off; or 20 | 50 | 100 | 200 | 500 | 1024 (KB)
    "lossless": False,
    "exact": False,
    "method": 4,  # WebP effort 0..6
    "avifSpeed": 6,  # AVIF speed 0 (slowest/best) .. 10 (fastest)
    "subsampling": "4:2:0",  # JPEG, AVIF: 4:4:4 | 4:2:2 | 4:2:0
    "progressive": True,  # JPEG
    "optimize": True,  # JPEG, PNG, GIF
    "compressionLevel": 6,  # PNG 0..9
    "quantize": False,  # PNG 8-bit TinyPNG-style palette
    "colors": 256,  # PNG quantize, GIF: 32 | 64 | 128 | 256
    "dither": True,  # PNG quantize, GIF
    "tiffCompression": "tiff_lzw",  # tiff_lzw | tiff_adobe_deflate | packbits | jpeg | raw
    "bmpBitDepth": 32,  # 24 | 32
    "icoSize": 256,  # 16 | 32 | 48 | 64 | 128 | 256
    "icoMultiSize": True,
    "pdfDpi": 150,  # 72 | 150 | 300
    "dpi": 0,  # 0 = keep original; or 72 | 150 | 300 | 600
    "backgroundColor": "#FFFFFF",  # #FFFFFF | #000000 | #F5F5F7 | #1C1C1E
    # Universal zero-typing transforms
    "resizeMode": "original",  # original | scale | preset | upscale
    "scalePercent": 100,  # 25 | 50 | 75 | 100 | 150 | 200
    "upscaleFactor": 2,  # 2 | 4 (smart crisp upscale)
    "resolutionPreset": "1080p",
    "fitMode": "inside",  # inside | cover | contain | fill
    "resample": "lanczos",  # lanczos | bicubic | bilinear | nearest
    "rotate": 0,  # 0 | 90 | 180 | 270
    "flipH": False,
    "flipV": False,
    "grayscale": False,
    "autoContrast": False,
    "sharpen": "none",  # none | subtle | crisp
    "keepMetadata": False,
}

SMART_PRESETS = [
    {
        "id": "web-fast",
        "label": "Web Fast",
        "subtitle": "WebP · 82%",
        "patch": {
            "format": "webp",
            "quality": 82,
            "lossless": False,
            "method": 4,
            "resizeMode": "original",
            "keepMetadata": False,
        },
    },
    {
        "id": "ultra-tiny",
        "label": "Ultra Tiny",
        "subtitle": "AVIF · 65%",
        "patch": {
            "format": "avif",
            "quality": 65,
            "avifSpeed": 6,
            "subsampling": "4:2:0",
            "keepMetadata": False,
        },
    },
    {
        "id": "apple-heic",
        "label": "Apple HEIC",
        "subtitle": "HEIC · 85%",
        "patch": {
            "format": "heic",
            "quality": 85,
            "resizeMode": "original",
            "keepMetadata": False,
        },
    },
    {
        "id": "studio-png",
        "label": "Studio",
        "subtitle": "PNG · Lossless",
        "patch": {
            "format": "png",
            "compressionLevel": 7,
            "quantize": False,
            "optimize": True,
            "resizeMode": "original",
            "keepMetadata": True,
        },
    },
    {
        "id": "photo-jpg",
        "label": "Photo",
        "subtitle": "JPEG · 88%",
        "patch": {
            "format": "jpeg",
            "quality": 88,
            "progressive": True,
            "optimize": True,
            "subsampling": "4:2:0",
            "keepMetadata": False,
        },
    },
    {
        "id": "app-icon",
        "label": "App Icon",
        "subtitle": "ICO · Multi",
        "patch": {
            "format": "ico",
            "icoSize": 256,
            "icoMultiSize": True,
            "fitMode": "cover",
            "keepMetadata": False,
        },
    },
]
