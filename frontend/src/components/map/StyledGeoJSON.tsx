/** Restyle a Leaflet GeoJSON layer when selection changes without recreating its geometry. */

import { useEffect, useRef } from "react";
import { useMap } from "react-leaflet";
import L from "leaflet";
import type { Feature, FeatureCollection, Geometry } from "geojson";
import type { LeafletMouseEvent, PathOptions } from "leaflet";

export interface StyledGeoJSONProps {
  data: FeatureCollection | null;
  /**
   * Bump only when the feature set changes (new scan, refetch, import).
   * Style-only changes must NOT change this or the win is lost.
   */
  dataKey: string | number;
  /** Bump when any styling input changes (focus, verdicts, merge selection). */
  styleKey: string | number;
  /**
   * When set, only restyle these detection ids. Omit / empty → full `setStyle`
   * (merge selection changes, first paint, etc.).
   */
  styleTouchIds?: number[] | null;
  style: (feature?: Feature<Geometry>) => PathOptions;
  onFeatureClick?: (feature: Feature<Geometry>, event: LeafletMouseEvent) => void;
  /** Optional dedicated pane name; created on demand with `paneZIndex`. */
  pane?: string;
  paneZIndex?: number;
}

export default function StyledGeoJSON({
  data,
  dataKey,
  styleKey,
  styleTouchIds = null,
  style,
  onFeatureClick,
  pane,
  paneZIndex,
}: StyledGeoJSONProps) {
  const map = useMap();
  const layerRef = useRef<L.GeoJSON | null>(null);

  // Latest style/click/data read through refs so the layer is created once and
  // never has to be torn down just to pick up a new closure.
  const styleRef = useRef(style);
  styleRef.current = style;
  const clickRef = useRef(onFeatureClick);
  clickRef.current = onFeatureClick;
  const dataRef = useRef(data);
  dataRef.current = data;
  const touchRef = useRef(styleTouchIds);
  touchRef.current = styleTouchIds;

  useEffect(() => {
    if (pane && !map.getPane(pane)) {
      const created = map.createPane(pane);
      if (paneZIndex != null) created.style.zIndex = String(paneZIndex);
    }
    const layer = L.geoJSON(undefined, {
      pane,
      style: (feature) => styleRef.current(feature as Feature<Geometry> | undefined),
      onEachFeature: (feature, featureLayer) => {
        featureLayer.on("click", (event) => {
          clickRef.current?.(feature as Feature<Geometry>, event as LeafletMouseEvent);
        });
      },
    });
    layer.addTo(map);
    layerRef.current = layer;
    // Seed from the ref: this effect can re-run (pane change) without the data
    // effect firing, which would otherwise leave an empty layer on the map.
    const initial = dataRef.current;
    if (initial && initial.features.length > 0) layer.addData(initial);
    return () => {
      layer.remove();
      layerRef.current = null;
    };
  }, [map, pane, paneZIndex]);

  useEffect(() => {
    const layer = layerRef.current;
    if (!layer) return;
    layer.clearLayers();
    const next = dataRef.current;
    if (next && next.features.length > 0) layer.addData(next);
    // Intentionally keyed on `dataKey`, not `data`: the collection object is
    // rebuilt on every verdict, but its feature set usually has not changed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dataKey]);

  useEffect(() => {
    const layer = layerRef.current;
    if (!layer) return;
    const touch = touchRef.current;
    if (touch && touch.length > 0) {
      const idSet = new Set(touch);
      layer.eachLayer((featureLayer) => {
        const feat = (featureLayer as L.Layer & { feature?: Feature<Geometry> }).feature;
        const id = Number(feat?.properties && (feat.properties as { id?: unknown }).id);
        if (!idSet.has(id)) return;
        if (featureLayer instanceof L.Path) {
          featureLayer.setStyle(styleRef.current(feat));
        }
      });
      return;
    }
    layer.setStyle((feature) => styleRef.current(feature as Feature<Geometry> | undefined));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [styleKey]);

  return null;
}
