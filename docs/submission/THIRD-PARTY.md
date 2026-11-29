# Third-party components and sources

FleetGuard source is distributed under the [MIT License](../../LICENSE). External software, services and map data retain their respective license and attribution terms.

| Component | Use | Upstream terms or notice |
| --- | --- | --- |
| Python 3.12 | Application, planner and test runtime | [Python Software Foundation license](https://docs.python.org/3.12/license.html) |
| confluent-kafka 2.16.2 | Python Kafka client for the three services | [Apache 2.0 license and bundled notices](https://github.com/confluentinc/confluent-kafka-python/blob/v2.16.2/LICENSE) |
| Leaflet 1.9.4 | Vendored map code and stylesheet | [Included BSD 2-Clause notice](../../public/vendor/leaflet/LICENSE) · [Upstream license](https://github.com/Leaflet/Leaflet/blob/v1.9.4/LICENSE) |
| OpenStreetMap | Map tiles with map attribution | [OpenStreetMap contributors and ODbL](https://www.openstreetmap.org/copyright) · [Tile usage policy](https://operations.osmfoundation.org/policies/tiles/) |
| OpenRouteService | Optional live heavy-vehicle directions | [Hosted service terms](https://account.heigit.org/info/tos) |
| Condense | Hosted stream processing and managed Kafka workspace | [Condense documentation](https://docs.condense.io/) |
| GitHub Actions and Python Docker base image | CI and deployment builds | [GitHub Actions](https://docs.github.com/actions) · [Python official image](https://hub.docker.com/_/python) |

The built-in telemetry, orders, site details and road geometry are synthetic test inputs. The figures in this directory were rendered for this submission from the repository design and the documented test results. Their editable source is [render_figures.py](render_figures.py).
