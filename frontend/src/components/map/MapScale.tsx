/** A metre scale bar at the bottom-left of the map, for judging building size. */
import { useEffect } from "react";
import { useMap } from "react-leaflet";
import L from "leaflet";

/** Metric only, so the bar uses the same metres as footprint area. */
export default function MapScale() {
  const map = useMap();
  useEffect(() => {
    const control = L.control.scale({
      position: "bottomleft",
      metric: true,
      imperial: false,
    });
    control.addTo(map);
    return () => {
      control.remove();
    };
  }, [map]);
  return null;
}
