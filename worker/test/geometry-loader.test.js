import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { test } from "node:test";

const source = readFileSync(new URL("../../geometry-loader.js", import.meta.url), "utf8");
const context = { TextDecoder };
context.window = context;
vm.runInNewContext(source, context);

const loader = context.GeometryLoader;

function geoJsonFile(data) {
  const contents = JSON.stringify(data);
  return {
    name: "upload.geojson",
    size: new TextEncoder().encode(contents).byteLength,
    async arrayBuffer() {
      return new TextEncoder().encode(contents).buffer;
    },
  };
}

test("GeoJSON uploads validate features and count them", async () => {
  const result = await loader.load(geoJsonFile({
    type: "FeatureCollection",
    features: [{
      type: "Feature",
      properties: {},
      geometry: { type: "Point", coordinates: [13.4, 52.5] },
    }],
  }));
  assert.equal(result.featureCount, 1);
});

test("GeoJSON uploads reject malformed collections and out-of-range coordinates", async () => {
  await assert.rejects(
    loader.load(geoJsonFile({ type: "FeatureCollection", features: { length: 1 } })),
    /invalid or oversized feature collection/,
  );
  await assert.rejects(
    loader.load(geoJsonFile({
      type: "Feature",
      properties: {},
      geometry: { type: "Point", coordinates: [13.4, 91] },
    })),
    /invalid GeoJSON coordinate/,
  );
});

test("published upload limit matches the enforced per-file limit", () => {
  assert.equal(loader.limits.uploadMiB, 10);
});
