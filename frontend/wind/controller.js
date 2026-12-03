import { decodeField, focusedTrailBounds, sampleField, validateMetadata, windFromBearing } from "./utils.js?v=wind-3";
import { prepareTrails, WindPrimitive } from "./renderer.js?v=wind-3";

export class WindController
{
  constructor(viewer, configuration = {}, onFit = () => {})
  {
    this.viewer        = viewer;
    this.configuration = configuration;
    this.onFit         = onFit;
    this.metadata      = null;
    this.field         = null;
    this.primitive     = null;
    this.request       = null;
    this.trailRequest  = null;
    this.focusKey      = "";
    this.listeners     = new AbortController();
    this.destroyed     = false;
    this.loading       = false;
    this.hoverTime     = 0;
    this.options       = {
      paused:  window.matchMedia("(prefers-reduced-motion: reduce)").matches,
      density: 1,
      opacity: 0.8,
      speed:   4,
    };
    this.element = (name) => document.getElementById(`wind-${name}`);

    this.bindControls();
    this.bindProbe();
    this.removeCameraMove = viewer.camera.moveEnd.addEventListener(() => this.refreshTrails());
    this.removeRenderError = viewer.scene.renderError.addEventListener((_scene, error) =>
    {
      if (!this.primitive)
      {
        return;
      }
      // Isolate this optional layer once, then allow the normal map loop to
      // resume. An unrelated persistent graphics error is not retried forever.
      this.trailRequest?.abort();
      this.clearPrimitive();
      this.field = null;
      this.setState("Wind rendering stopped after a graphics error. Retry wind to reload the layer.", "error");
      console.error("Wind graphics recovery:", error);
      setTimeout(() =>
      {
        if (!this.destroyed && !this.viewer.isDestroyed())
        {
          this.viewer.useDefaultRenderLoop = true;
        }
      }, 0);
    });
    this.updatePause();
    this.load();
  }

  listen(name, event, action)
  {
    this.element(name).addEventListener(event, action, { signal: this.listeners.signal });
  }

  bindControls()
  {
    this.listen("toggle", "change", () =>
    {
      if (this.element("toggle").checked)
      {
        this.load();
      }
      else
      {
        this.request?.abort();
        this.trailRequest?.abort();
        this.clearPrimitive();
        this.field = null;
        this.setState("Wind hidden", "off");
      }
    });
    this.listen("height", "change", () => this.load());
    this.listen("retry", "click", () => this.load());
    this.listen("fit", "click", () =>
    {
      if (!this.metadata)
      {
        return;
      }
      const C      = window.Cesium;
      const bounds = this.metadata.bounds;
      const points = C.Cartesian3.fromDegreesArray([
        bounds.west, bounds.south, bounds.east, bounds.south,
        bounds.east, bounds.north, bounds.west, bounds.north,
      ]);
      const sphere = C.BoundingSphere.fromPoints(points);
      this.onFit(this.metadata);
      this.viewer.camera.flyToBoundingSphere(sphere, {
        duration: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 1.2,
        offset:   new C.HeadingPitchRange(C.Math.toRadians(8), C.Math.toRadians(-48), sphere.radius * 2.8),
      });
    });
    this.listen("pause", "click", () =>
    {
      this.options.paused = !this.options.paused;
      this.updatePause();
    });
    for (const name of ["density", "opacity", "speed"])
    {
      this.listen(name, "input", () =>
      {
        this.options[name] = Number(this.element(name).value);
        this.element(`${name}-value`).textContent = name === "speed"
          ? `${this.options[name]}×`
          : `${Math.round(this.options[name] * 100)}%`;
      });
    }
    document.addEventListener("visibilitychange", () => this.updatePause(), { signal: this.listeners.signal });
  }

  updatePause()
  {
    this.element("pause").textContent = this.options.paused ? "Resume animation" : "Pause animation";
    this.element("pause").setAttribute("aria-pressed", String(this.options.paused));
    if (this.primitive)
    {
      const steady = this.metadata?.simulation?.kind === "synthetic"
        ? "Simulated snapshot · animated flow"
        : "Steady model field · horizontal flow";
      this.setState(this.options.paused ? "Animation paused" : steady, "ready");
    }
  }

  setState(message, state)
  {
    const enabled = this.element("toggle").checked;
    this.loading = state === "loading";
    this.element("status").textContent        = message;
    this.element("status").dataset.state      = state;
    this.element("retry").hidden              = state !== "error";
    this.element("summary").hidden            = !enabled;
    this.element("summary").dataset.state     = state;
    this.element("summary-state").textContent = state === "loading" ? "LOADING"
      : state === "error" ? "UNAVAILABLE" : this.options.paused ? "PAUSED" : "FLOWING";
    this.element("pause").disabled  = !enabled || state !== "ready";
    this.element("height").disabled = !enabled || !this.metadata;
    this.element("fit").disabled    = !this.metadata;
    for (const name of ["density", "opacity", "speed"])
    {
      this.element(name).disabled = !enabled;
    }
    if (state !== "ready")
    {
      this.element("sample").textContent = message;
    }
  }

  clearPrimitive()
  {
    if (this.primitive)
    {
      this.viewer.scene.primitives.remove(this.primitive);
      this.primitive = null;
    }
  }

  updateSource()
  {
    const metadata   = this.metadata;
    const simulation = metadata.simulation;
    const synthetic  = simulation?.kind === "synthetic";
    this.element("source").textContent        = metadata.title || "Local NetCDF wind field";
    this.element("kind").textContent          = synthetic ? "SIMULATED" : "MODEL";
    this.element("summary-model").textContent = synthetic ? "SIMULATED · FROZEN SNAPSHOT" : "STEADY MODEL FIELD";
    this.element("kind").dataset.synthetic    = String(synthetic);
    this.element("summary-model").dataset.synthetic = String(synthetic);

    const model = [];
    if (synthetic)
    {
      model.push(`${simulation.model || "Synthetic wind demo"}.`);
      if (Number.isFinite(simulation.meanSpeed10m) && Number.isFinite(simulation.meanWindFromDegrees))
      {
        model.push(`Mean wind: ${simulation.meanSpeed10m} m/s at 10 m, from ${simulation.meanWindFromDegrees}°.`);
      }
      if (simulation.description)
      {
        model.push(simulation.description);
      }
    }
    this.element("model").textContent = model.join(" ");
    this.element("model").hidden      = !synthetic;

    const reference = metadata.verticalDatum === "unknown"
      ? "Height follows model ground. Its vertical datum is unknown; elevations are provisionally displayed as ellipsoid heights."
      : `Height follows model ground. Vertical reference: ${metadata.verticalDatum}.`;
    const playback = synthetic
      ? "A frozen wind snapshot: particles animate the selected horizontal slice, while the wind values remain fixed. Playback speed changes animation only; readings stay in physical m/s."
      : "Shows the selected horizontal slice. Playback speed changes animation only; readings stay in physical m/s.";
    this.element("reference").textContent = `${reference} ${playback}`;
    const terrain = this.element("terrain");
    terrain.textContent = metadata.terrainSource ? `Terrain: ${metadata.terrainSource}` : "";
    terrain.hidden      = !metadata.terrainSource;
    if (synthetic && metadata.terrainSource)
    {
      const credit       = document.createElement("a");
      credit.textContent = "Mapzen / USGS / NOAA";
      credit.href        = "https://github.com/tilezen/joerd/blob/master/docs/attribution.md";
      credit.target      = "_blank";
      credit.rel         = "noopener noreferrer";
      credit.title       = metadata.terrainSource;
      terrain.replaceChildren("Terrain: ", credit);
    }
  }

  trailFocus()
  {
    const C         = window.Cesium;
    const rectangle = this.viewer.camera.computeViewRectangle(C.Ellipsoid.WGS84);
    const view      = rectangle ? {
      west:  C.Math.toDegrees(rectangle.west),
      south: C.Math.toDegrees(rectangle.south),
      east:  C.Math.toDegrees(rectangle.east),
      north: C.Math.toDegrees(rectangle.north),
    } : null;
    const bounds = focusedTrailBounds(this.metadata.bounds, view);
    const key    = bounds ? Object.values(bounds).map((value) => value.toFixed(3)).join(",") : "regional";
    return { bounds, key };
  }

  async refreshTrails()
  {
    if (this.destroyed || !this.field || this.loading || !this.element("toggle").checked)
    {
      return;
    }
    const focus = this.trailFocus();
    if (focus.key === this.focusKey)
    {
      return;
    }
    this.trailRequest?.abort();
    this.trailRequest = new AbortController();
    const signal     = this.trailRequest.signal;
    const field      = this.field;
    try
    {
      const prepared = await prepareTrails(field, signal, focus.bounds);
      signal.throwIfAborted();
      if (this.destroyed || field !== this.field)
      {
        return;
      }
      const elapsed = this.primitive?.elapsed || 0;
      this.clearPrimitive();
      this.primitive         = this.viewer.scene.primitives.add(new WindPrimitive(this.viewer.scene, prepared, this.options));
      this.primitive.elapsed = elapsed;
      this.focusKey          = focus.key;
    }
    catch (error)
    {
      if (!signal.aborted && !this.destroyed)
      {
        // The previous layer stays usable if a camera-specific rebuild fails.
        console.warn("Wind view adjustment:", error);
      }
    }
  }

  async checkedResponse(url, signal)
  {
    const response = await fetch(url, { signal });
    if (!response.ok)
    {
      let detail = `Wind request failed (${response.status}).`;
      try
      {
        const payload = await response.json();
        detail        = typeof payload.detail === "string" ? payload.detail : detail;
      }
      catch
      {
        // An HTML proxy error still gets the useful HTTP status above.
      }
      const error  = new Error(detail);
      error.status = response.status;
      throw error;
    }
    return response;
  }

  async load(refreshed = false)
  {
    if (this.destroyed || !this.element("toggle").checked)
    {
      return;
    }
    this.request?.abort();
    this.trailRequest?.abort();
    this.request = new AbortController();
    const signal = this.request.signal;
    this.clearPrimitive();
    this.field = null;
    this.setState("Preparing wind field…", "loading");

    try
    {
      if (!this.metadata)
      {
        const response = await this.checkedResponse(this.configuration.metadataUrl || "/api/wind/metadata", signal);
        const metadata = validateMetadata(await response.json());
        signal.throwIfAborted();
        const chosenHeight = Number(this.element("height").value);
        this.metadata      = metadata;
        this.element("height").replaceChildren(...this.metadata.levels.map((height) =>
        {
          const option       = document.createElement("option");
          option.value       = String(height);
          option.textContent = `${height} m AGL`;
          return option;
        }));
        this.element("height").value    = String(metadata.levels.includes(chosenHeight) ? chosenHeight : metadata.defaultHeight);
        this.element("height").disabled = false;
        this.updateSource();
      }

      const height   = Number(this.element("height").value);
      const fieldUrl = new URL(this.metadata.fieldUrl, window.location.origin);
      fieldUrl.searchParams.set("height", String(height));
      fieldUrl.searchParams.set("id", this.metadata.id);
      this.element("summary-height").textContent = `${height} m AGL`;
      const response = await this.checkedResponse(fieldUrl, signal);
      const field    = decodeField(await response.arrayBuffer(), this.metadata);
      signal.throwIfAborted();
      const focus    = this.trailFocus();
      const prepared = await prepareTrails(field, signal, focus.bounds);
      signal.throwIfAborted();
      if (this.destroyed)
      {
        return;
      }
      this.field     = field;
      this.focusKey  = focus.key;
      this.primitive = this.viewer.scene.primitives.add(new WindPrimitive(this.viewer.scene, prepared, this.options));
      this.updatePause();
      this.element("sample").textContent = "Move across the map to inspect wind";
      this.refreshTrails();
    }
    catch (error)
    {
      if (signal.aborted || this.destroyed)
      {
        return;
      }
      if (error.status === 409 && !refreshed)
      {
        this.metadata = null;
        await this.load(true);
        return;
      }
      this.clearPrimitive();
      this.setState(error.message || "The wind field could not load.", "error");
      console.error("Wind layer:", error);
    }
  }

  bindProbe()
  {
    const C       = window.Cesium;
    const scene   = this.viewer.scene;
    const sample  = new Float64Array(4);
    const handler = new C.ScreenSpaceEventHandler(scene.canvas);
    this.probe    = handler;
    handler.setInputAction((movement) =>
    {
      const now = performance.now();
      if (!this.field || !this.element("toggle").checked || now - this.hoverTime < 100)
      {
        return;
      }
      this.hoverTime = now;
      let position;
      if (scene.pickPositionSupported)
      {
        position = scene.pickPosition(movement.endPosition);
      }
      position ||= this.viewer.camera.pickEllipsoid(movement.endPosition, C.Ellipsoid.WGS84);
      if (!position)
      {
        this.element("sample").textContent = "Move across the map to inspect wind";
        return;
      }
      const cartographic = C.Cartographic.fromCartesian(position);
      const value        = sampleField(this.field, C.Math.toDegrees(cartographic.longitude),
                                       C.Math.toDegrees(cartographic.latitude), sample);
      if (!value)
      {
        this.element("sample").textContent = "Outside valid wind coverage";
        return;
      }
      const speed   = Math.hypot(value[0], value[1]);
      const bearing = speed < 0.05 ? "Calm" : `from ${Math.round(windFromBearing(value[0], value[1])) % 360}°`;
      const up      = `${value[2] >= 0 ? "+" : ""}${value[2].toFixed(2)}`;
      this.element("sample").textContent = `${speed.toFixed(1)} m/s · ${bearing} · ↑ ${up} m/s`;
    }, C.ScreenSpaceEventType.MOUSE_MOVE);
  }

  destroy()
  {
    this.destroyed = true;
    this.request?.abort();
    this.trailRequest?.abort();
    this.listeners.abort();
    this.removeRenderError();
    this.removeCameraMove();
    this.probe?.destroy();
    this.clearPrimitive();
    this.field = null;
  }
}
