# Network Rail TPS Schematic & Geographical Track Model Explorer

Interactive web explorer for the **Network Rail TPS Schematic Model** and **NWR Geographical Track Model (OSGB36)** backed by PostgreSQL 16 and FastAPI.

## Reference Data Prerequisite (Not Distributed)

This repository **does not** distribute Network Rail reference datasets. You must obtain the following three datasets separately before building or deploying the container:

1. **TPS Infrastructure & Schematic Model**: Extracted XML file (e.g. `XML_p.xml`) or compressed archive (`TPS_Data.tar.gz` / `.zip`).
2. **NWR Geographical Track Model (OSGB36)**: Extracted Shapefile directory (containing `NWR_TrackNodes.shp`, `NWR_TrackCentreLines.shp`, `NWR_ELRs.shp`, `NWR_Waymarks.shp`, and accompanying `.dbf`/`.shx`/`.prj` files) or compressed `.zip` archive (e.g. `NWR_TrackModel20261026` or `NWR_TrackModel20261026.zip`).
3. **Network Fusion Dataset (Alan Morrison / GeoFurlong)**: Directory containing the 7 CSV files (`nf_core.csv`, `nf_tracks.csv`, `nf_elevation.csv`, `nf_climate.csv`, `nf_geology.csv`, `nf_gazetteer.csv`, `nf_curvature.csv`) or compressed archive (`network_fusion_2026-10-26.zip`).

## Configuring Reference Data Paths in the `Dockerfile`

Place your obtained reference datasets inside the project root (they are automatically ignored by `.gitignore`) and configure their paths at the top of [`Dockerfile`](./Dockerfile):

```dockerfile
ARG TPS_MODEL_PATH=./XML_p.xml
ARG NWR_MODEL_PATH=./NWR_TrackModel20261026
ARG NF_MODEL_PATH=./network_fusion_2026-10-26
```

> Both extracted files/directories and compressed archives (`.tar.gz`, `.tgz`, `.zip`) are supported automatically by the ingestion pipeline.

You can also pass custom paths at build time without editing the file:

```bash
docker compose build \
  --build-arg TPS_MODEL_PATH=./TPS_Data.tar.gz \
  --build-arg NWR_MODEL_PATH=./NWR_TrackModel20261026.zip \
  --build-arg NF_MODEL_PATH=./network_fusion_2026-10-26.zip
```

### Production Deployment Recommendation: Volume Mounting

In production, rather than baking large datasets (~750 MB total) into immutable container images, mount external or persistent storage volumes directly:

```yaml
services:
  backend:
    environment:
      XML_PATH: /data/tps
      NWR_DIR: /data/nwr
      NF_DIR: /data/network_fusion
    volumes:
      - /opt/rail_data/tps:/data/tps:ro
      - /opt/rail_data/nwr:/data/nwr:ro
      - /opt/rail_data/network_fusion:/data/network_fusion:ro
```

## Running the Application

```bash
docker compose up --build -d
```

Once running, open **http://localhost:8090** in your browser. On first launch, the backend streams and indexes both models into PostgreSQL automatically.

## Key Features

- **Dual-View Synchronized Explorer**: Seamless TPS Schematic (`netx, nety`), NWR Geographical Track Model (OSGB36 + OSM basemap), and Split Dual View with cross-model asset highlighting.
- **TPS-to-Geographic Track Matching**: Multi-factor scoring engine matching TPS signals, points, buffers, and tracks onto NWR centrelines (see [`docs/TPS_TO_GEOGRAPHIC_MATCHING.md`](./docs/TPS_TO_GEOGRAPHIC_MATCHING.md)).
- **Engineers' Possessions (PICOP / T3) & Worksites (ES)**:
  - Multi-line possessions with freeform line names, multi-From/To limits (fan-in/fan-out with shared trunk deduplication), and direction-aware straight-route Dijkstra on both TPS & NWR graphs.
  - Automatic internal crossover highlighting and post-save **Isolated Track Detection** with hover-to-highlight preview and automatic expansion to real protecting signals, points, or buffer stops.
  - Interactive TPS **`+ Pick Track`** hover-highlight & click-to-toggle extra track segments per line entry.
  - Per-possession visibility toggles and persisted visual styles (`PATCH /api/possessions/{id}/style`).
  - **Weekly Operating Notice (WON) Export & Merge Builder** supporting Separate Lines, Merge All, Custom Groups, line ordering, custom heading overrides, blocking-point tick boxes, and layout persistence (`POST /api/possessions/{id}/won`).
  - See [`docs/ENGINEERS_POSSESSIONS.md`](./docs/ENGINEERS_POSSESSIONS.md) for architecture, algorithms, and API details.

## Running Code Quality & Testing Pipeline

To run the full isolated Docker testing pipeline — **Pylint (`10.00/10`)**, **Pytest (`>= 90%` coverage gate)**, and **Node.js JS syntax & unit tests** — and automatically tear down the pipeline on completion:

```bash
./run_tests.sh
```

To run the 196-case live TPS-to-NWR track matching regression suite against PostgreSQL:

```bash
docker exec nr_schematic_app python3 test_track_matching.py
```


