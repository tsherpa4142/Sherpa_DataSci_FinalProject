/**
 * Browser entry (TypeScript). Mounts React, Leaflet CSS, and routes to AreaApp.
 * All scan/review/export logic runs in Python on port 8011 — not in this file.
 */
import { BrowserRouter } from "react-router-dom";
import React from "react";
import ReactDOM from "react-dom/client";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import "./styles/sherp-tokens.css";
import "./styles/sherp-global.css";
import "./styles/map-shell.css";
import "./styles/sherp-panels.css";
import "./index.css";
import AreaApp from "./AreaApp";

L.Control.Attribution.prototype.options.prefix = false;

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter><AreaApp /></BrowserRouter>
  </React.StrictMode>,
);
