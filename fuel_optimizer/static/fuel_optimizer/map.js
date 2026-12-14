"use strict";

const byId = (id) => document.getElementById(id);
const map = L.map("map").setView([39.5, -98.35], 4);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, routing by <a href="https://project-osrm.org/">OSRM</a>',
}).addTo(map);
const layers = L.layerGroup().addTo(map);

const money = (value) => value.toLocaleString("en-US", { style: "currency", currency: "USD" });

// Station text comes from a data file, so it is only ever inserted as text.
function element(tag, text, children = []) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  node.append(...children);
  return node;
}

function describeStop(stop) {
  const approximate = stop.coordinate_precision === "city" ? " (approximate position)" : "";
  return [
    element("strong", stop.station_name),
    element("small", `${stop.address}, ${stop.city}, ${stop.state}${approximate}`),
    element("small", `Mile ${stop.distance_from_start_miles.toFixed(0)}: ` +
      `${stop.gallons_purchased.toFixed(2)} gal at $${stop.price_per_gallon.toFixed(3)} = ${money(stop.cost)}`),
  ];
}

function show(result) {
  const fuel = result.fuel_summary;
  const rows = {
    "Distance": `${result.route.distance_miles.toLocaleString("en-US")} mi`,
    "Driving time": `${(result.route.duration_minutes / 60).toFixed(1)} h`,
    "Fuel used": `${fuel.total_gallons_consumed.toFixed(2)} gal`,
    "Fuel bought": `${fuel.total_gallons_purchased.toFixed(2)} gal`,
    "Fuel cost": money(fuel.total_fuel_cost),
  };
  for (const [name, value] of Object.entries(rows)) {
    byId("summary").append(element("dt", name), element("dd", value));
  }
  const line = L.geoJSON(result.route.geometry, { style: { color: "#14608a", weight: 5 } });
  layers.addLayer(line);
  for (const place of [result.start, result.destination]) {
    layers.addLayer(L.marker([place.latitude, place.longitude])
      .bindPopup(element("span", place.resolved_name)));
  }
  for (const stop of result.fuel_stops) {
    byId("stops").append(element("li", "", describeStop(stop)));
    layers.addLayer(L.circleMarker([stop.latitude, stop.longitude],
      { radius: 8, color: "#fff", weight: 2, fillColor: "#c2410c", fillOpacity: 1 })
      .bindPopup(element("div", "", describeStop(stop))));
  }
  map.fitBounds(line.getBounds(), { padding: [30, 30] });
  byId("status").textContent = fuel.number_of_stops
    ? `${fuel.number_of_stops} fuel stops` : "No fuel stop needed: the starting tank is enough.";
}

byId("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  layers.clearLayers();
  byId("summary").replaceChildren();
  byId("stops").replaceChildren();
  byId("status").className = "";
  byId("status").textContent = "Planning…";
  byId("submit").disabled = true;
  try {
    const response = await fetch(API_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ start: byId("start").value, destination: byId("destination").value }),
    });
    const body = await response.json();
    if (!body.success) throw new Error(body.error.message);
    show(body);
  } catch (error) {
    byId("status").className = "error";
    byId("status").textContent = error.message;
  } finally {
    byId("submit").disabled = false;
  }
});
