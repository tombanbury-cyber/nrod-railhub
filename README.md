# nrod-railhub 🚂

Real-time UK rail monitoring using Network Rail's open data feeds.  Combines VSTP (schedules), TRUST (movements), and TD (signalling) data into human-readable departure-board style output.

## Features

- 📊 **Live train tracking** - Monitor trains by headcode or UID across multiple data sources
- 🗺️ **Location enrichment** - Converts TIPLOC/STANOX codes to station names
- 💾 **SQLite persistence** - Historical event storage and analysis
- 🌐 **Web dashboard** - Browser-based train tracking interface
- 🏷️ **Operation classification** - Conservative operation labels with evidence on Home and train detail
- 🎯 **Smart filtering** - Track specific trains, areas, or view everything
- 🖥️ **Interactive mode** - Real-time curses-based terminal dashboard

## Quick Start

### Prerequisites

- Python 3.9+
- Network Rail Data Feeds account (free): https://publicdatafeeds.networkrail.co.uk/

### Installation

```bash
# Clone repository
git clone https://github.com/tombanbury-cyber/nrod-railhub. git
cd nrod-railhub

# Install dependencies
pip install stomp.py flask

# Run (replace with your credentials)
python3 nrod_railhub.py --user your. email@example.com --password yourpassword
```

### Basic Usage

```bash
# Monitor a specific train
python3 nrod_railhub.py --user USER --password PASS --headcode 2C90

# Track all trains with web dashboard
python3 nrod_railhub.py --user USER --password PASS --db-path rail.db --web-port 8080

# Run in interactive mode with real-time terminal dashboard
python3 nrod_railhub.py --user USER --password PASS --interactive

# Filter to specific signalling area in interactive mode
python3 nrod_railhub.py --user USER --password PASS --td-area EK --interactive
```

## Configuration File

As an alternative to passing command-line arguments, you can use a YAML configuration file. This is especially useful for persistent settings like credentials and cache paths.

### Creating a Configuration File

Copy the sample configuration:

```bash
cp config.sample.yaml config.yaml
```

Edit `config.yaml` with your credentials and preferences:

```yaml
# Network Rail credentials
user: your_email@example.com
password: your_password

# Display options
width: 120
log_level: info

# Filtering
headcode: 2C90  # Optional: monitor specific train
toc_filter: ["SE", "GW"]  # Optional: filter to specific TOCs for schedule downloads

# Optional TOC-to-TD-area mappings
toc_td_areas:
  SE: [EK, WK]
  SW: WR
```

Mappings are synchronized with the `toc_td_areas` database table at startup. Removed YAML entries are removed from the database, while mappings added through other sources (such as the web dashboard) are preserved.

### Schedule Downloads

The application can download and use daily timetable data to enrich train information. **Schedule downloads are now TOC-specific** to reduce storage and bandwidth usage.

**Configuration:**
```yaml
# Enable schedule downloads for specific Train Operating Companies
toc_filter: ["SE", "GW"]  # Southeastern, Great Western Railway
```

**Behavior:**
- **When `toc_filter` is configured:** Downloads schedules only for the specified TOCs
  - Uses per-TOC endpoints (e.g., `CIF_HU_TOC_FULL_DAILY` for Southeastern)
  - Format: JSON (despite "CIF" in the type name)
  - Smaller download size (15-20MB per TOC vs 300MB for full dataset)
  - Extracts TIPLOC location data from schedule files
  - Enriches location resolver with TOC-specific stations
  
- **When `toc_filter` is NOT configured:** Schedule downloads are disabled
  - Displays: "Per-TOC schedule downloads are disabled"
  - Application continues without timetable enrichment
  - VSTP (late-notice changes) still provides schedule data

**Business Codes vs Sector Codes:**
Schedule downloads use 2-letter **business codes** (e.g., HU, HY, HW). These are different from:
- **Sector codes**: Numeric codes (80, 84, 88) that appear in TRUST messages
- **TOC codes**: Our canonical identifiers (SE, SW, SN)

**Available TOC Codes and Business Codes:**
- `SE` - Southeastern (business code: HU)
- `SW` - South Western Railway (business code: HY)
- `SN` - Southern (business code: HW)
- `SR` - ScotRail (business code: HA)
- `EM` - East Midlands Railway (business code: EM)
- `VT` - Avanti West Coast (business code: HF)
- See [TOCResolver](nrod_railhub/resolvers.py) for complete list

**Note:** Only TOCs with known business codes support schedule downloads.

### Using the Configuration File

```bash
# Use config file (command-line args still override config values)
python3 nrod_railhub.py --config config.yaml

# Override specific config values via command line
python3 nrod_railhub.py --config config.yaml --headcode 1A23 --width 150
```

**Note:** Command-line arguments always take precedence over configuration file values, allowing flexible overrides.

For a complete list of all available configuration options with descriptions, see [config.sample.yaml](config.sample.yaml).

## Interactive Mode

The `--interactive` flag launches a curses-based real-time terminal dashboard with multiple pages for monitoring different aspects of the rail data system.

### Pages

The interactive dashboard has 7 pages accessible via Tab or number keys:

1. **TD Messages** (Page 1) - Train Describer berth stepping and signal events
2. **TRUST Messages** (Page 2) - Train movement and activation messages
3. **VSTP Messages** (Page 3) - Schedule updates and locations
4. **Error Log** (Page 4) - Warning and error messages from all components
5. **Database Inserts** (Page 5) - Database operations (TRUST/VSTP/TD upserts)
6. **HTTP Requests** (Page 6) - Web dashboard requests (when web server is enabled)
7. **Interesting Trains** (Page 7) - Diesels, ECS, specials, steam, and track equipment

Each page displays:
- **Connection status** - Live STOMP connection state
- **Message rates** - Real-time message throughput
- **Filters** - Active headcode, UID, and area filters
- **Page-specific content** - Scrolling updates for that data type

### Interactive Mode Controls

| Key | Action |
|-----|--------|
| `q` | Quit the application |
| `p` | Pause/resume updates |
| `c` | Clear current page buffer |
| `Tab` | Cycle through pages (1→2→3→4→5→6→7→1) |
| `1-7` | Jump directly to page 1-7 |

### Periodic Redraw

The dashboard automatically redraws every 5 seconds to prevent screen corruption from terminal resize or other issues.

### Example Interactive Mode

```bash
# Monitor specific train interactively
python3 nrod_railhub.py --user USER --password PASS --headcode 2C90 --interactive

# Monitor multiple TD areas interactively
python3 nrod_railhub.py --user USER --password PASS --td-area EK --td-area AD --interactive

# Interactive mode with web dashboard (HTTP requests visible on page 6)
python3 nrod_railhub.py --user USER --password PASS --interactive --db-path rail.db --web-port 8080
```

## Example Output

```
15:18  2C90  12:51→13:58  Woking → London Waterloo   +3m
      Last:  Clapham Junction (87701) plat 13

15:19  1A23  14:30→16:45  London Paddington → Bristol Temple Meads   On time
      Last: Reading (RDG)
```

## Command-Line Options

### Essential

| Option | Description |
|--------|-------------|
| `--config PATH` | Path to YAML configuration file (command-line args override config) |
| `--user` | Network Rail username (required) |
| `--password` | Network Rail password (required) |
| `--headcode XXXX` | Filter to specific headcode (e.g. 2C90) |
| `--uid XXXXX` | Filter to specific train UID |

### Output & Display

| Option | Description |
|--------|-------------|
| `--interactive` | Run in interactive curses mode with real-time dashboard |
| `--width N` | Console output width (default:  96) |
| `--log-level LEVEL` | Set log level: verbose, info, warning, error (default: error) |
| `--verbose` | Show raw message previews |
| `--trace-headcode` | Debug filtered train visibility |
| `--no-only-changes` | Print even when output unchanged |
| `--repeat-after N` | Allow repeating output after N seconds (default: 300) |

### Persistence & Web

| Option | Description |
|--------|-------------|
| `--db-provider {sqlite,postgres}` | Database backend (default: sqlite); see [docs/database_providers.md](docs/database_providers.md) |
| `--db-path PATH` | SQLite database file path (required for the sqlite provider) |
| `--db-url URL` | PostgreSQL URL (required for the postgres provider; or set `NROD_RAILHUB_DB_URL`) |
| `--web-port PORT` | Start web dashboard on this port (requires a configured database) |

PostgreSQL support is optional (`pip install -r requirements-postgres.txt`) and does not migrate existing SQLite data. `td_listener.py` remains SQLite-only; the visualisation API supports both (`--config PATH` selects the YAML).

### Data Sources

| Option | Description |
|--------|-------------|
| `--td-area XX` | Filter to TD area(s), repeatable |
| `--corpus-cache PATH` | CORPUS reference data cache location |
| `--corpus-refresh` | Force re-download CORPUS |
| `--smart-cache PATH` | SMART berth data cache location |
| `--smart-refresh` | Force re-download SMART |
| `--schedule-cache PATH` | Daily timetable cache location |
| `--schedule-refresh` | Force re-download schedule |
| `--no-schedule` | Disable timetable enrichment |

## Web Dashboard

When `--web-port` is set, open `http://localhost: PORT` in your browser:

- **Home** - Latest TD state for all tracked trains
- **Operation classification** - Matched CIF metadata shows an operation label, evidence, source, and confidence on Home and train detail
- **Filter by area** - Click area pill to filter (e.g. EK, AD, WR)
- **Train detail** - Click headcode for event history
- **Events** - Recent TD berth movements
- **Interesting trains** - Special services grouped by type with current location
- **VSTP** - View and filter VSTP schedules with sorting and pagination
- **CIF** - View and filter CIF schedules by TOC, headcode, status, etc.
- **TRUST** - View TRUST train movement data
- **RTT** - Search Realtime Trains services at a CRS or TIPLOC location by time, showing headcodes, UIDs and live times
- **Mapper** - Configure and rebuild berth-signal correlation mappings

The dashboard and the visualisation app share a shadcn/ui-style theme in
`web/static/theme.css`. Edit the colour tokens at the top of that file to re-theme both.
Both follow your system's light or dark setting until you use the theme toggle.
There is no frontend build step.

Headcode-pattern clues are not presented as confirmed operations.

RTT lookups are optional and made on demand. Add `rtt_token: "your-access-token"`
to the YAML file passed with `--config`, or set `NROD_RAILHUB_RTT_TOKEN` in
the server environment (which takes precedence). Obtain a long-lived access token
from the [RTT API portal](https://api-portal.rtt.io). Protect the configuration
file (for example, `chmod 600 nrod.yaml`) and do not share or commit the token.
Access and time windows
depend on your RTT entitlements and rate limits. Location searches return RTT
service identities, not TRUST train IDs; the headcode link searches locally
recorded TRUST state and can include multiple services with the same headcode.
The dashboard listens on all interfaces and does not provide authentication;
restrict access to trusted users, who could otherwise use your RTT allowance.

### Railtours and Heritage Events

The **Railtours** page (`/railtours`) lists upcoming events from [UK Railtours](https://www.ukrailtours.com/),
[RailAdvent](https://www.railadvent.co.uk/) and [Belmond](https://www.belmond.com/en/trains/europe/uk).
The main process checks them every 6 hours and raises an alert when an event is added, cancelled or
moved to another date, and again 7 days before it runs.

| Setting | Default | Meaning |
|---------|---------|---------|
| `events_check_hours` | `6` | Hours between checks (minimum 1; `0` disables) |
| `events_alert_days` | `7` | Alert this many days before an event |
| `events_ntfy_url` | none | Also push alerts to an [ntfy](https://ntfy.sh) topic, e.g. `https://ntfy.sh/your-topic` |

- The first check of each site records what is already listed without calling it new.
- RailAdvent tours beyond the current month are read from individual tour pages, 60 per check, so the
  first full list takes a day or two to build. Empty stock and light engine movements are left out.
- Belmond journeys show no departure dates because the pages that may be read automatically do not
  include them. Dated British Pullman and Britannic Explorer runs appear under RailAdvent.
- If a site changes its layout, the page shows an error for that source and keeps the last known events.

### Schedule Filtering and Sorting

Both VSTP and CIF schedule pages support:

- **Filtering**: UID, headcode, status, category, date ranges
  - CIF schedules also support filtering by TOC code
- **Sorting**: Click column headers to sort (ascending/descending)
- **Pagination**: 50 records per page with navigation controls
- **Details**: Click UID to expand and view schedule locations with times and platforms

### Mapper Configuration

The Mapper page allows you to adjust the parameters used for correlating berth step movements with signal events:

- **pre_ms**: Milliseconds to look back before a berth step event (default: 1000)
- **post_ms**: Milliseconds to look forward after a berth step event (default: 5000)
- **tau_ms**: Time constant for exponential weighting (default: 2500)

You can rebuild the correlation scores with new parameters without re-collecting data. The rebuild processes existing observations and regenerates the `berth_signal_scores` table.

### Normalized C-Class movement model

For TD C-Class events (`CA`/`CB`/`CC`), the database now stores normalized berth transitions in `td_berth_movements`:

- `ts_ms`, `ts_iso`, `td_area`, `headcode`, `from_berth`, `to_berth`
- `source_event_id` linking back to `td_berth_events.id`
- `source_msg_type` and `evidence_json` preserving raw extraction evidence

The extractor is deterministic and de-duplicates repeated activity, while safely ignoring incomplete/reset records and out-of-order rows that cannot produce a reliable berth-to-berth transition.

Historical backfill is repeatable using `RailDB.rebuild_td_berth_movements()`, which rebuilds normalized transitions from existing `td_berth_events` without requiring fresh live traffic.

## TD-Only Listener

`td_listener.py` is a minimal, TD-only companion script in the repository root. It subscribes to the TD feed only (no VSTP/TRUST processing), parses berth stepping (`CA`/`CB`/`CC`) and signalling S-class (`SF`/`SG`/`SH`) events, and stores them in SQLite. Berth events are written to `td_berth_events` and signal events to `td_signal_events` (schema compatible with the main `RailDB` tables), in addition to a generic `td_events` table kept for backwards compatibility. All tables are indexed by area/headcode/time.

It reads the same YAML config file format as `nrod_railhub.py`:

```bash
# Using command-line args
python3 td_listener.py --user you@example.com --password secret --db-path td_events.db

# Using the same config.yaml used by nrod_railhub.py
python3 td_listener.py --config config.yaml

# Filter to specific TD area(s), repeatable
python3 td_listener.py --config config.yaml --td-area EK --td-area WR
```

## Architecture

```
Network Rail STOMP Feeds
  ├─ VSTP_ALL (schedule changes)
  ├─ TRAIN_MVT_ALL_TOC (movements)
  └─ TD_ALL_SIG_AREA (signalling)
         ↓
    Listener (stomp.py)
         ↓
    HumanView (in-memory cache)
         ↓
    ┌────────────┬──────────────┐
    ↓            ↓              ↓
 Console    RailDB (SQLite)  Web Dashboard
```

## How It Works

1. **Connect** - Establishes STOMP connection to Network Rail's broker
2. **Subscribe** - Listens to VSTP, TRUST, and TD topics
3. **Enrich** - Downloads CORPUS (station names) and SMART (berth locations)
   - Automatically handles double-encoded JSON from Network Rail API
   - Caches reference data locally for performance
   - Refreshable via `--corpus-refresh` and `--smart-refresh` flags
4. **Join** - Combines data sources by headcode/UID
5. **Display** - Renders unified view with delays, locations, and schedules

## Data Sources Explained

| Feed | Purpose | Example |
|------|---------|---------|
| **VSTP** | Late-notice schedule changes | New service added for engineering work |
| **TRUST** | Train activation, arrivals, departures | Train 2C90 departed Woking +3 min late |
| **TD** | Signaller's view of berth occupancy | Headcode 2C90 moved from berth 0152→0154 |
| **CORPUS** | Station/location reference data | Maps STANOX 87701 to "Clapham Junction" |
| **SMART** | Berth stepping reference data | Maps TD area EK berth 0152 to Gillingham platform 1 |

### Reference Data Updates

When `--db-path` is set and `--user`/`--password` are supplied, startup automatically creates the CORPUS/SMART tables (`corpus_tiploc`, `smart_steps`, ...) and imports them if missing, so no separate `nrod_ref_import.py` run is needed. If credentials or network are unavailable, a warning/error is logged and startup continues.

Reference data (CORPUS and SMART) can be refreshed periodically:

```bash
# Manual refresh
python3 nrod_railhub.py --user USER --password PASS --corpus-refresh --smart-refresh

# Automated refresh service (runs every 24 hours)
python3 -m nrod_railhub.services.ref_import_service
```

**Note:** Network Rail's SMART data may be double-encoded (JSON string within JSON). The application automatically detects and handles this format transparently.

## Rail Domain Glossary

- **Headcode** - 4-character train identifier (e.g. `2C90`)
- **UID** - Unique train schedule identifier (e.g. `C43876`)
- **TIPLOC** - Timing Point Location code (e.g. `CLPHMJC` = Clapham Junction)
- **STANOX** - Station Number (e.g. `87701` = Clapham Junction)
- **CRS** - 3-letter station code (e.g. `WAT` = Waterloo)
- **TD Area** - Signalling control area (e.g. `EK` = East Kent, `AD` = Ashford)
- **Berth** - Track circuit identifier within TD area
- **SMART** - Signalling Maintenance Analysis and Renewal Tool (berth reference data)
- **CORPUS** - Corporate Reference System (location reference data)

## Troubleshooting

### Connection Issues

```
[2025-12-31T15:30:00Z] CONNECT FAILED 2:  ConnectionError
```

**Solutions:**
- Check Network Rail credentials at https://publicdatafeeds.networkrail.co.uk/
- Verify firewall allows outbound port 61618
- Check Network Rail service status

### Missing Location Names

```
15:18  2C90  CLPHMJC → WATRLMN
```

**Solutions:**
- Run with `--corpus-refresh` to download latest reference data
- Some locations may not be in CORPUS (rare)

### Empty Output

**Possible causes:**
- Filtered headcode not running today
- TD area filter too restrictive
- Trains not yet activated (try again later in the day)

## Performance Tips

- Use `--headcode` or `--uid` filters to reduce processing
- Set `--no-schedule` for faster startup (disables timetable enrichment)
- Limit `--td-area` to areas you care about
- SQLite database grows ~1MB/day per active area

## Enhanced Berth Resolution

### TD Area Names
The application includes a comprehensive TD area code mapping (200+ areas) based on the [Network Rail Open Data Wiki](https://wiki.openraildata.com/index.php/List_of_Train_Describers). Examples:
- `EK` = East Kent (Gillingham)
- `ER` = Eastleigh
- `AD` = Ashford
- `WL` = Waterloo

### Inferred Berth Data
When SMART reference data doesn't include a berth, the system automatically falls back to **inferred berth-signal mappings** derived from historical TD events. This:
- Uses the `berth_signal_scores` table populated by the mapper
- Correlates berth change events (CA) with signal events (SF)
- Provides STANOX and location name even for berths not in official SMART data
- Marked with `event="INFERRED"` to distinguish from official SMART entries

**To enable inferred berth fallback:**
```bash
# Requires --db-path to be set (for database access)
python3 nrod_railhub.py --user USER --password PASS --db-path rail.db --enable-mapper
```

The mapper processes TD events in real-time to build statistical correlations between berth steps and signal addresses.

## Contributing

Contributions welcome! Areas needing help: 

- [ ] Automated tests (pytest)
- [ ] Additional reference data sources (e.g. BPLAN)
- [ ] Performance optimization for large databases
- [ ] Docker container

See `copilot-instructions.md` for development guidelines.

## License

MIT License - see LICENSE file

## Acknowledgements

- [Network Rail Open Data Feeds](https://publicdatafeeds.networkrail.co.uk/)
- [OpenRailData Wiki](https://wiki.openraildata.com/)
- [stomp.py](https://github.com/jasonrbriggs/stomp.py) by Jason R Briggs

## Support

- 🐛 **Issues:** https://github.com/tombanbury-cyber/nrod-railhub/issues
- 📖 **Wiki:** https://wiki.openraildata.com/
- 💬 **Discussions:** https://github.com/tombanbury-cyber/nrod-railhub/discussions
