// Run with Node.js: node tests/wind_math.mjs
import assert from "node:assert/strict";
import * as math from "../frontend/wind/utils.js";

const bounds = { west: 114.15, south: 22.30, east: 114.17, north: 22.32 };
const meta   = { width: 2, height: 2, bounds, levels: [100], units: "m/s" };
const values = new Float32Array([
  10, 0, 1, 100,  10, 0, 1, 200,
  10, 0, 1, 300,  10, 0, 1, 400,
]);
const field  = { ...meta, data: values };
const near   = (actual, expected, tolerance = 1e-8) => assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} != ${expected}`);

math.validateMetadata(meta);
assert.throws(() => math.validateMetadata({ ...meta, units: "mph" }));
assert.throws(() => math.decodeField(new ArrayBuffer(4), meta));
near(math.sampleField(field, 114.16, 22.31)[3], 250);
assert.equal(math.sampleField(field, 114.14, 22.31), null);
near(math.sampleField(field, bounds.west, bounds.south)[3], 100);
near(math.sampleField(field, bounds.east, bounds.north)[3], 400);

const missing = { ...field, data: values.slice() };
missing.data[12] = NaN;
assert.equal(math.sampleField(missing, 114.16, 22.31), null);
near(math.sampleField(missing, bounds.west, bounds.south)[0], 10);

const path = math.tracePath(field, 114.155, 22.31, 10);
assert.ok(path.length > 2);
assert.ok(path.at(-1).longitude > path[0].longitude);
near(path.at(-1).latitude, path[0].latitude);
// Ten metres per second for 40 seconds should travel about 400 metres.
const distance = (path.at(-1).longitude - path[0].longitude) * Math.PI / 180 *
                 6378137 / Math.sqrt(1 - 0.0066943799901413165 * Math.sin(22.31 * Math.PI / 180) ** 2) *
                 Math.cos(22.31 * Math.PI / 180);
near(distance, 10 * path.at(-1).time, 0.01);
assert.ok(path.every((point) => point.longitude <= bounds.east && point.latitude <= bounds.north));
near(math.windFromBearing(10, 0), 270);
near(math.windFromBearing(0, -10), 0);
assert.ok(math.adaptiveTrailCount(30000, 1, 4200) < math.adaptiveTrailCount(3000, 1, 4200));
assert.equal(math.adaptiveTrailCount(3000, 2, 12), 12);
near(math.visibleTailSeconds(3000), 26);
near(math.visibleTailSeconds(60000), 100);
near(math.visibleTailSeconds(200000), 180);
const regionalBounds = { west: 113.72, south: 22.05, east: 114.56, north: 22.67 };
const focused        = math.focusedTrailBounds(regionalBounds, bounds);
assert.ok(focused.west <= bounds.west && focused.east >= bounds.east);
assert.ok(focused.south <= bounds.south && focused.north >= bounds.north);
assert.equal(math.focusedTrailBounds(regionalBounds, regionalBounds), null);
assert.equal(math.focusedTrailBounds(regionalBounds, { west: 115, south: 23, east: 116, north: 24 }), null);
assert.equal(math.focusedTrailBounds(regionalBounds, null), null);
const clipped = math.focusedTrailBounds(regionalBounds, { west: 113.70, south: 22, east: 113.8, north: 22.1 });
near(clipped.west, regionalBounds.west);
near(clipped.south, regionalBounds.south);
console.log("Wind math checks passed: orientation, units, interpolation, missing-data boundaries, physical advection, regional tails and focused seed coverage.");
