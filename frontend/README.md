# Footprint review map

Use the map to review outlines against aerial imagery. Open **Scan** to collect or revisit detections and **Review** to keep or reject them. **Layers** controls the overlays. **Database** shows export options and review activity.

The map displays Esri World Imagery. The scanner requests its own crops from USGS NAIP Plus. A roof may look different on the map when the two services show photographs from different dates.

## Development

Run `npm run dev` from the repository root to start the local services together. The Vite server runs on port 5181 and forwards `/api` calls to the Python review API. Use `npm test` for the frontend suite and `npm run build` to type-check and bundle the client.

[App.tsx](src/App.tsx) connects the map, selection and review tools. [FootprintMap.tsx](src/components/FootprintMap.tsx) draws the layers. The [sidebar components](src/components/sidebar/) contain the review controls, and the [API clients](src/lib/) handle requests and downloads.
