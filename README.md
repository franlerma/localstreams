# LocalStreams 📺

LocalStreams is a FastAPI application designed to facilitate the generation and streaming of M3U playlists for TV channels. This project allows users to easily access a personalized playlist with television channels broadcasting over the internet, supporting multiple streaming protocols including AceStream, StreamLink, HLS, and Brightcove through a containerized microservices architecture. 🌐

## Main Features ✨

- **FastAPI** as main web framework for high performance
- **Real-time streaming** of AceStream and StreamLink content
- **Brightcove extractor** with automatic token renewal
- **HLS multiplexing** to combine separate video and audio streams
- **Dynamic M3U templates** with Jinja2 variable support
- **Modular architecture** with separate handlers for each streaming protocol
- **Multi-container architecture** with Docker Compose
- **Integrated health checks** for monitoring
- **Custom StreamLink plugins** (e.g., Mitele)
- **Security middleware** and robust error handling
- **Optimized cache management** for streaming
- **Channel icon support** (picons)
- **Structured JSON logging** for easier log analysis

## Architecture 🏗️

### Services

The project consists of three main services:

- **localstreams**: Main FastAPI application (port 15123)
- **acexy**: AceStream proxy (port 8080)
- **acestream**: AceStream HTTP engine (internal port 6878)

### Project Structure

```
localstreams/
├── app/
│   ├── localstream.py          # Main FastAPI application
│   ├── config.py               # Configuration and environment variables
│   ├── handlers/               # Handlers for different endpoints
│   │   ├── __init__.py
│   │   ├── streamlink.py       # StreamLink streaming
│   │   ├── acestream.py        # AceStream streaming
│   │   ├── hls_mux.py          # HLS multiplexing (video+audio)
│   │   └── brightcove.py       # Generic Brightcove extractor
│   ├── utils/                  # Utilities
│   │   ├── __init__.py
│   │   └── logging.py          # Logging configuration
│   └── requirements.txt        # Python dependencies
├── data/
│   └── m3u/                    # Example M3U templates
├── resources/
│   └── plugins/                # Custom StreamLink plugins
├── docker-compose.yml          # Multi-service configuration
├── Dockerfile                  # Application image
└── Makefile                    # Simplified commands
```

## Installation ⚙️

### Prerequisites

- 🐳 Docker
- 🐙 Docker Compose
- 🛠️ Make (optional, for simplified commands)

### Step-by-step Installation

1. **Clone the repository:**
   ```bash
   git clone https://github.com/franlerma/localstreams.git
   cd localstreams
   ```

2. **Create volume directories:**
   ```bash
   make volumes-create
   # Or manually:
   sudo mkdir -p /opt/docker/volumes/localstreams/{m3u,picon,tmp,state}
   sudo chown 1001:1001 /opt/docker/volumes/localstreams/state
   ```

3. **Create your M3U playlists:**
   
   Create your playlist files in the M3U directory:
   ```bash
   # Example: create a basic playlist
   sudo nano /opt/docker/volumes/localstreams/m3u/channels.m3u
   ```
   
   See the [M3U Template Example](#m3u-template-example) section below for detailed instructions on creating playlists.

4. **Build the image:**
   ```bash
   make build
   # Or directly with docker:
   docker build -t franlerma/localstreams .
   ```

5. **Start services:**
   ```bash
   make up
   # Or with docker-compose:
   docker compose up -d
   ```

## Makefile Commands 🛠️

The project includes a Makefile to simplify common operations:

```bash
make help              # Show help
make build             # Build Docker image
make up                # Start services
make down              # Stop services
make restart           # Restart services
make logs              # View logs in real-time
make status            # View service status
make shell             # Access container
make volumes-create    # Create volume directories
make clean             # Docker cleanup
make info              # System information
```

## Configuration 📋

### Main Environment Variables

All environment variables are centralized in `app/config.py`:

```bash
# FastAPI application port
ACESTREAM_APP_PORT=15123

# AceStream configuration
ACESTREAM_PROXY_HOST=acexy
ACESTREAM_PROXY_PORT=8080

# StreamLink
STREAMLINK_BINARY=streamlink
STREAMLINK_CHUNKSIZE=131072
STREAMLINK_MUX_FORMAT=mpegts       # "matroska" supports VP9/AV1, but those channels are not shared

# Shared streams
STREAM_GRACE_SECONDS=10            # Keep a process alive after its last client leaves
STREAM_CLIENT_BUFFER_BYTES=16777216  # A client further behind than this is disconnected
STREAM_PRELOAD_BYTES=2097152       # Recent data sent to a client joining a running stream

# /play
PLAY_SOURCE_TIMEOUT=8              # Seconds per source, if another one is waiting for its place
PLAY_SOURCE_MAX_TIMEOUT=15         # Seconds per source, if none is waiting
PLAY_SLOW_SOURCE_TIMEOUT=20        # Seconds for Brightcove and GlobalMEST
PLAY_STAGGER=2                     # Seconds without video before opening the next source too
PLAY_MAX_PARALLEL=3                # Sources being opened at once
PLAY_FAILURE_TTL=120               # Seconds a failed source goes last
PLAY_SUCCESS_TTL=600               # Seconds a source that worked is tried first
PLAY_PROBE_SECONDS=10              # Seconds a better source is tested in the background (0 = never)

# collect
COLLECT_CACHE_TTL=300              # Seconds an external playlist is kept

# Blacklist
BLACKLIST_FILE=/data/m3u/play_blacklist.txt
BLACKLIST_REFRESH_SECONDS=30       # How often to check whether the file has changed

# Last working ID
LAST_WORKING_FILE=/data/state/last_working.json
LAST_WORKING_AFTER_SECONDS=60      # Seconds playing before an ID is saved
LAST_WORKING_TTL_DAYS=7            # Days it is kept (0 = never use it)

# Directories
APP_M3U_DIR=/data/m3u
APP_LOG_LEVEL=INFO
APP_MAX_CONNECTIONS=100
```

### Volume Structure

```
/opt/docker/volumes/localstreams/
├── m3u/          # M3U playlist templates
├── picon/        # Channel icons
└── tmp/          # AceStream temporary cache
```

## API Endpoints 🔌

### 1. StreamLink (`/streamlink/video`)

Stream content using StreamLink.

**Parameters:**
- `url`: URL of the stream to play (required)
- `quality`: Stream quality (optional, default: `best`)

**Example:**
```
http://localhost:15123/streamlink/video?url=https://example.com/stream&quality=720p
```

### 2. AceStream (`/acestream/video`)

Stream content using AceStream protocol.

**Parameters:**
- `id`: AceStream ID (40 hexadecimal characters, required)
- `quality`: Stream quality (optional)

**Example:**
```
http://localhost:15123/acestream/video?id=b897de3e62d7c6bee9ef1107d972f3d1075e03ff
```

### 3. HLS Multiplexer (`/hls/mux`)

Combine separate HLS video and audio streams into a single stream using FFmpeg.

**Parameters:**
- `video`: M3U8 video stream URL (required)
- `audio`: M3U8 audio stream URL (required)

**Example:**
```
http://localhost:15123/hls/mux?video=https://cdn.com/video.m3u8&audio=https://cdn.com/audio.m3u8
```

**Features:**
- Uses FFmpeg with `-c copy` (no re-encoding, low CPU usage)
- Automatically combines video and audio streams
- Outputs MPEG-TS format compatible with most players

### 4. Brightcove Extractor (`/brightcove/extract`)

Automatically extract and stream content from any website using Brightcove player.

**Parameters:**
- `url`: URL of the webpage containing the Brightcove player (required)

**Features:**
- ✅ Automatically detects video and audio streams
- ✅ Supports multiple CDNs (Brightcove, Cloudfront, Fastly)
- ✅ Automatically renews tokens on each request
- ✅ Combines video and audio if separated
- ✅ Handles different stream configurations
- ✅ No manual URL maintenance required

**Examples:**
```
# Website with Brightcove player
http://localhost:15123/brightcove/extract?url=https://example.com/live

# Another channel
http://localhost:15123/brightcove/extract?url=https://channel.tv/directo
```

**TiviMate Usage:**
```m3u
#EXTINF:-1 tvg-name="Channel 1",Channel 1
http://192.168.1.100:15123/brightcove/extract?url=https://channel1.tv/directo

#EXTINF:-1 tvg-name="Channel 2",Channel 2
http://192.168.1.100:15123/brightcove/extract?url=https://channel2.tv/live
```

**Benefits:**
- **Zero maintenance**: No need to manually update URLs
- **Universal**: Works with any site using Brightcove
- **Automatic tokens**: Renewed on each access
- **Low consumption**: FFmpeg uses `-c copy` (no re-encoding)

### 5. Dynamic M3U (`/m3u/{filename}.m3u`)

Generate dynamic M3U playlists based on Jinja2 templates.

**Template Variables:**
- `{{scheme}}` - Protocol (http/https)
- `{{hostname}}` - Hostname
- `{{port}}` - Port
- `{{base_url}}` - Complete base URL
- Any parameter passed via query string

**Example:**
```
http://localhost:15123/m3u/playlist.m3u?custom_param=value
```

### 6. Picons (`/picon/{filename}`)

Serve channel icons.

**Example:**
```
http://localhost:15123/picon/channel_logo.png
```

### 7. First Working Source (`/play`)

Receives several sources for the same channel and serves the first one that works, in order. The choice is made when the channel is opened: if the stream drops later, it does not switch to another source.

**Parameters:**
- `src`: source, repeated once per option (required). Accepts `type:value` (`streamlink`, `acestream`, `brightcove`, `globalmest`), the URL of another LocalStreams endpoint, or any other stream URL (served as a redirect)
- `quality`: quality for the sources that do not set their own (optional)

If a source gives no video within `PLAY_STAGGER` seconds, the next one is opened alongside it, and the first to give video wins. At most `PLAY_MAX_PARALLEL` sources are being opened at once. When more are waiting, one that gives no video within `PLAY_SOURCE_TIMEOUT` seconds makes way, unless it has worked before; otherwise it has `PLAY_SOURCE_MAX_TIMEOUT` seconds. So a lower source can win if a better one is slow to start.

The source that worked is tried first for `PLAY_SUCCESS_TTL` seconds, and gets a second try if it fails. Sources that fail go last for `PLAY_FAILURE_TTL` seconds, then 5 and 30 times longer if they keep failing.

When a lower resolution source found by `collect` wins, up to two better AceStream sources keep being tested in the background, without touching what is being watched. One that gives at least `PLAY_PROBE_SECONDS` seconds of video in that time is used the next time the channel is opened. Opening another channel stops the test.

**Last working ID:** for each channel searched with `collect`, `play` saves the AceStream ID that has been playing without gaps for `LAST_WORKING_AFTER_SECONDS`. If no playlist has that channel any more, or the lists can't be fetched, that ID is tried. It is kept by channel name, not by playlist, expires after `LAST_WORKING_TTL_DAYS` and respects the blacklist. The file is written to `/data/state`, which must be writable by user 1001.

Use the [`play` macro](#available-macros) instead of writing these URLs by hand.

**Blacklist:** `play` never uses the AceStream IDs listed in `play_blacklist.txt`, in the M3U directory. One ID per line; anything after `#` is a comment:

```
cd101f9de15832fe55317a092fc3d1644e4ff291   # never starts
```

It applies to IDs written in `play` and to those found by `collect`, not to `/acestream/video`. The list is kept in memory, and changes to the file apply within `BLACKLIST_REFRESH_SECONDS`, without a restart.

### 8. Find a Channel in an External Playlist (`/collect`)

Finds a channel by name in an M3U playlist. Meant to be used inside `play` through the [`collect` macro](#available-macros); opened directly, it returns the matches as JSON, which helps to check what a name finds and which IDs are blacklisted.

**Parameters:**
- `url`: URL of the M3U playlist (required)
- `name`: channel name, repeated for alternative names (required)

Names must match exactly once quality marks (`1080p`, `FHD`, `4K`...), symbols, case, accents and spaces are ignored. `M+ LaLiga` finds `M+ LALIGA 1080p **` but not `M+ LaLiga 2` or `DAZN LaLiga`. Results are sorted by the resolution in their name, best first.

The playlist is read when the channel is opened and kept for `COLLECT_CACHE_TTL` seconds. If it stops responding, the last copy is used.

### 9. Health Check (`/check_health`)

Verify the status of the AceStream service.

**Example:**
```
http://localhost:15123/check_health
```

## Usage 🖥️

### Application Access

Once services are started, the application will be available at:
- **Main port**: http://localhost:15123
- **Health check**: http://localhost:15123/check_health

### M3U Template Example

**File**: `/opt/docker/volumes/localstreams/m3u/example.m3u`

#### Available Macros

LocalStreams includes pre-defined Jinja2 macros in `app/templates/macros.j2` that are **automatically imported** into all M3U templates. These macros simplify URL generation:

**Available macros:**
- `streamlink(url)` - Generate StreamLink endpoint URL
- `acestream(id)` - Generate AceStream endpoint URL
- `brightcove(url)` - Generate Brightcove extractor endpoint URL
- `globalmest(url)` - Generate GlobalMEST extractor endpoint URL
- `play(source, source, ...)` - Serve the first source that works, in order
- `collect(playlist_url, name, ...)` - Sources of a channel in an external M3U playlist, for use inside `play`

`play` accepts `type:value` strings, the result of other macros, or both. `quality` is optional:

```jinja2
{{ play(
    'streamlink:https://www.rtve.es/play/videos/directo/canales-lineales/la-1/',
    acestream('b897de3e62d7c6bee9ef1107d972f3d1075e03ff'),
    quality='720p'
) }}
```

`collect` can be combined with other sources, and accepts alternative names for the same channel:

```jinja2
{{ play(
    collect('http://192.168.1.10:16123/list.m3u', 'M+ LaLiga', 'Movistar LaLiga'),
    'acestream:b897de3e62d7c6bee9ef1107d972f3d1075e03ff'
) }}
```

Macros encode the URLs they receive, so pass them unencoded.

**Template variables available in macros:**
- `{{scheme}}` - Protocol (http/https)
- `{{hostname}}` - Server hostname
- `{{port}}` - Server port

#### Example without macros (verbose):

```m3u
#EXTM3U
#EXTVLCOPT--http-reconnect=true

#EXTINF:-1 tvg-logo="{{base_url}}/picon/la1.png" tvg-name="LA 1 HD" tvg-id="LA1.es", La 1
{{scheme}}://{{hostname}}:{{port}}/streamlink/video?url=https://www.rtve.es/play/videos/directo/canales-lineales/la-1/

#EXTINF:-1 tvg-logo="{{base_url}}/picon/telecinco.png" tvg-name="Telecinco" tvg-id="TELE5.es", Telecinco
{{scheme}}://{{hostname}}:{{port}}/acestream/video?id=b897de3e62d7c6bee9ef1107d972f3d1075e03ff

#EXTINF:-1 tvg-logo="{{base_url}}/picon/brightcove.png" tvg-name="Brightcove Channel" tvg-id="BC.es", Brightcove
{{scheme}}://{{hostname}}:{{port}}/brightcove/extract?url=https://example.com/live
```

#### Example with macros (recommended):

```m3u
#EXTM3U
#EXTVLCOPT--http-reconnect=true

#EXTINF:-1 tvg-logo="{{base_url}}/picon/la1.png" tvg-name="LA 1 HD" tvg-id="LA1.es", La 1
{{ streamlink('https://www.rtve.es/play/videos/directo/canales-lineales/la-1/') }}

#EXTINF:-1 tvg-logo="{{base_url}}/picon/telecinco.png" tvg-name="Telecinco" tvg-id="TELE5.es", Telecinco
{{ acestream('b897de3e62d7c6bee9ef1107d972f3d1075e03ff') }}

#EXTINF:-1 tvg-logo="{{base_url}}/picon/brightcove.png" tvg-name="Brightcove Channel" tvg-id="BC.es", Brightcove
{{ brightcove('https://example.com/live') }}

#EXTINF:-1 tvg-logo="{{base_url}}/picon/globalmest.png" tvg-name="7 Region de Murcia" tvg-id="7RM.es", 7RM
{{ globalmest('https://www.la7tv.es/video/a-la-carta/7tv-en-directo/20220810150726000939.html') }}

#EXTINF:-1 tvg-logo="{{base_url}}/picon/external.png" tvg-name="External Server" tvg-id="EXT.es", External Channel
http://{{iptvserver}}/stream.ts
```

#### Benefits of using macros:
- ✅ **Cleaner templates**: Less repetitive code
- ✅ **Easier maintenance**: Change URL structure in one place
- ✅ **No imports needed**: Macros are auto-imported in all `.m3u` files
- ✅ **Type safety**: Prevents typos in endpoint URLs

**Access with variables**:
```
http://localhost:15123/m3u/example.m3u?iptvserver=192.168.1.100:8080
```

#### Adding custom macros:

To add your own macros, edit `app/templates/macros.j2`:

```jinja2
{% macro my_custom_service(param) -%}
{{scheme}}://{{hostname}}:{{port}}/my_service/endpoint?param={{param}}
{%- endmacro %}
```

The macro will be automatically available in all M3U templates without any imports.

### StreamLink Plugins

The project supports custom StreamLink plugins located in `/resources/plugins/`. Currently includes:

- **mitele.py**: Plugin for Mediaset España (Mitele)

## Development 🔧

### Local Development

1. **Initial setup**:
   ```bash
   make dev-up
   ```

2. **View logs**:
   ```bash
   make logs
   ```

3. **Container access**:
   ```bash
   make shell
   ```

### Tests

```bash
pip install -r requirements-dev.txt
pytest
```

### Shared Streams

Clients watching the same StreamLink or HLS mux channel at the same quality share a single process (`app/utils/shared_stream.py`). Only MPEG-TS output can be shared; with any other format each client gets its own process.

### Adding New Handlers

The modular architecture makes it easy to add new streaming protocols:

1. Create a new file in `app/handlers/new_handler.py`
2. Define a `router = APIRouter()`
3. Add endpoints with decorators `@router.get()`, etc.
4. Export in `app/handlers/__init__.py`
5. Register in `app/localstream.py` with `app.include_router()`

**Example:**

```python
# app/handlers/new_handler.py
from fastapi import APIRouter

router = APIRouter()

@router.get("/new/endpoint")
async def my_endpoint():
    return {"status": "ok"}
```

```python
# app/handlers/__init__.py
from .new_handler import router as new_router
__all__ = [..., 'new_router']
```

```python
# app/localstream.py
from handlers import ..., new_router
app.include_router(new_router, tags=["new"])
```

### Logging

The logging system is centralized in `app/utils/logging.py`. All handlers use:

```python
logger = logging.getLogger("LocalStreams.module_name")
```

Structured JSON format for easier log analysis.

### Customization

- **Add plugins**: Place `.py` files in `resources/plugins/`
- **Modify templates**: Edit files in `/opt/docker/volumes/localstreams/m3u/`
- **Configure variables**: Modify `docker-compose.yml` or `app/config.py`

## Troubleshooting 🔍

### Common Issues

1. **Volume permission errors**:
   ```bash
   sudo chown -R 1001:1001 /opt/docker/volumes/localstreams/
   ```

2. **Port already in use**:
   ```bash
   make down
   # Change port in docker-compose.yml if necessary
   make up
   ```

3. **Network issues**:
   ```bash
   make logs
   # Verify connectivity between services
   ```

4. **AceStream cache full**:
   ```bash
   make volumes-clean
   ```

### Logs and Monitoring

```bash
make logs              # Real-time logs
make logs-tail         # Last 100 lines
make status            # Service status
```

## Dependencies 📦

See `app/requirements.txt` for the complete list. Main dependencies:

- FastAPI
- uvicorn
- aiohttp
- streamlink
- ffmpeg (system binary)

## Credits 🙏

- **AceXY Proxy**: Original project by [Javinator9889](https://github.com/Javinator9889/acexy)

## License 📜

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

## Contributing 🤝

Contributions are welcome. Please:

1. Fork the project
2. Create a branch for your feature
3. Commit your changes
4. Push to the branch
5. Open a Pull Request

## Support 💬

If you encounter issues or have questions:
- Open an [issue](https://github.com/franlerma/localstreams/issues)
- Review the documentation and logs
- Verify Docker configuration and permissions
