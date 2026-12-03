"use strict";

(() =>
{
  const element     = (id) => document.getElementById(id);
  const drones      = new Map();
  const notices     = new Map();
  const cards       = new Map();
  const bytesPerMB  = 1024 * 1024;
  const trailLimit  = 180;

  let config        = null;
  let viewer        = null;
  let tileset       = null;
  let selectedId    = null;
  let lastMessage   = 0;
  let telemetry     = null;
  let currentMode   = "demo";
  let addAttitude   = null;
  let unloading     = false;
  let residentTiles = 0;
  let tileFailures  = 0;
  let frameCount    = 0;
  let frameStart    = performance.now();
  let isFollowing  = false;
  let mapRequest   = 0;
  let activeLayer  = null;
  let activeDetail = "overview";
  let flatShader   = null;
  let backdrop     = null;
  let regionBounds = null;
  let windLayer    = null;

  const droneIcon = '<svg class="drone-glyph" viewBox="0 0 32 32" aria-hidden="true"><path d="m9 9 14 14M9 23 23 9"/><rect x="12" y="12" width="8" height="8" rx="2"/><circle cx="8" cy="8" r="5"/><circle cx="24" cy="8" r="5"/><circle cx="8" cy="24" r="5"/><circle cx="24" cy="24" r="5"/></svg>';

  function showNotice(key, message)
  {
    if (message)
    {
      notices.set(key, message);
    }
    else
    {
      notices.delete(key);
    }

    element("notice").hidden      = notices.size === 0;
    element("notice").textContent = Array.from(notices.values()).join(" ");
  }

  function connectionStatus(text, state = "")
  {
    element("connection-status").textContent = text;
    element("connection-status").className   = `connection-status ${state}`;
  }

  function setMode(mode)
  {
    currentMode = mode;
    const demo  = mode === "demo";
    const ros   = mode === "rosbridge";

    element("mode-badge").textContent       = demo ? "DEMO TELEMETRY" : ros ? "ROS TELEMETRY" : "AIRSIM TELEMETRY";
    element("mode-description").textContent = demo
      ? "Simulated flights over your actual 3D map."
      : ros ? "Live fleet discovery and read-only ROS telemetry." : "Vehicle state from your AirSim simulation.";
    element("selected-speed-label").textContent        = ros ? "Speed · 3D" : "Ground speed";
    element("selected-age-label").textContent          = ros ? "GPS age" : "Update age";
    element("selected-altitude-reference").textContent = ros ? "AirSim GPS" : demo ? "ellipsoid" : "AirSim GPS";
  }

  function harbourView(animate = true)
  {
    if (!viewer)
    {
      return;
    }

    stopFollowing();
    element("view-name").textContent = "Victoria Harbour";
    const center = Cesium.Cartesian3.fromDegrees(config.camera.longitude, config.camera.latitude, 0);
    const offset = new Cesium.HeadingPitchRange(Cesium.Math.toRadians(8), Cesium.Math.toRadians(-48), config.camera.height);

    if (!animate)
    {
      // Begin directly over the flight area instead of fetching tiles while
      // the camera travels from Cesium's initial globe-wide position.
      viewer.camera.lookAt(center, offset);
      viewer.camera.lookAtTransform(Cesium.Matrix4.IDENTITY);
      return;
    }

    viewer.camera.flyToBoundingSphere(new Cesium.BoundingSphere(center, 1900), {
      duration: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 1.2,
      offset,
    });
  }

  function stopFollowing()
  {
    isFollowing = false;

    if (viewer)
    {
      viewer.trackedEntity = undefined;
    }

    element("follow-button").textContent = "Follow drone";
    element("follow-button").classList.remove("active");
  }

  async function loadBackground()
  {
    try
    {
      const response = await fetch("/background/hong-kong.json");
      if (!response.ok)
      {
        throw new Error(`Background metadata request failed (${response.status}).`);
      }

      const metadata = await response.json();
      const image    = await Cesium.Resource.fetchImage({ url: metadata.imageUrl });
      if (unloading)
      {
        return;
      }

      regionBounds = Cesium.Rectangle.fromDegrees(...metadata.bounds);
      backdrop     = viewer.scene.primitives.add(new Cesium.Primitive({
        geometryInstances: new Cesium.GeometryInstance({
          geometry: new Cesium.RectangleGeometry({
            rectangle:    regionBounds,
            // Keep the backdrop below the supplied sea and terrain meshes.
            height:       -100,
            granularity:  Cesium.Math.toRadians(0.01),
            vertexFormat: Cesium.MaterialAppearance.MaterialSupport.TEXTURED.vertexFormat,
          }),
        }),
        appearance: new Cesium.MaterialAppearance({
          flat:        true,
          translucent: false,
          closed:      false,
          material: Cesium.Material.fromType("Image", {
            image,
            repeat: new Cesium.Cartesian2(1, 1),
            color:  Cesium.Color.WHITE,
          }),
        }),
        allowPicking: false,
        show:         element("background-toggle").checked,
      }));

      element("region-view").disabled                = false;
      element("background-description").textContent = "Greater Hong Kong · local imagery";
      showNotice("background", null);
    }
    catch (error)
    {
      element("background-description").textContent = "Background unavailable";
      showNotice("background", "The local background image could not load. Run scripts/download_background.py to restore it, then reload.");
      console.error(error);
    }
  }

  function selectDrone(id)
  {
    if (!drones.has(id))
    {
      return;
    }

    stopFollowing();
    selectedId = id;

    for (const [droneId, card] of cards)
    {
      card.classList.toggle("selected", droneId === id);
      card.setAttribute("aria-pressed", String(droneId === id));
    }

    for (const [droneId, drone] of drones)
    {
      if (drone.entity)
      {
        drone.entity.point.pixelSize = droneId === id ? 13 : 9;
      }
    }

    renderSelection();
  }

  function renderSelection()
  {
    const drone = drones.get(selectedId);

    element("follow-button").disabled = !drone?.data.positionValid || !viewer;
    element("vehicle-metadata").hidden = !drone?.data.metadata;
    element("selected-relative-row").hidden = !drone?.data.metadata?.heightReferenceValid;

    if (!drone)
    {
      element("selected-name").textContent = "Select a drone";
      element("selected-id").textContent   = "No vehicle selected";
      for (const name of ["altitude", "speed", "heading", "position", "age", "roll", "pitch", "velocity", "relative"])
      {
        element(`selected-${name}`).textContent = "—";
      }
      element("selected-status").textContent = "Waiting";
      return;
    }

    const data    = drone.data;
    const elapsed = Math.max(0, (Date.now() - drone.receivedAt) / 1000);
    const age     = currentMode === "rosbridge"
      ? Number.isFinite(data.ageSeconds) ? data.ageSeconds + elapsed : null
      : elapsed;
    const number  = (value, digits = 1) => Number.isFinite(value) ? value.toFixed(digits) : "—";

    element("selected-name").textContent     = data.name;
    element("selected-id").textContent       = `${data.id} · ${currentMode === "demo" ? "Simulated vehicle" : "AirSim vehicle"}`;
    element("selected-status").textContent   = currentMode === "rosbridge" ? data.status : age > 3 ? "Stale" : data.status;
    element("selected-altitude").textContent = number(data.altitude);
    element("selected-speed").textContent    = number(data.speed);
    element("selected-heading").textContent  = number(data.heading, 0);
    element("selected-position").textContent = data.positionValid ? `${number(data.latitude, 5)}, ${number(data.longitude, 5)}` : "—";
    element("selected-age").textContent      = number(age);
    element("selected-roll").textContent     = number(data.roll);
    element("selected-pitch").textContent    = number(data.pitch);
    element("selected-velocity").textContent = data.velocity
      ? `${number(data.velocity.east)} / ${number(data.velocity.north)} / ${number(data.velocity.up)} m/s` : "—";
    element("selected-relative").textContent = `${number(data.metadata?.heightAboveTakeoff)} m from takeoff reference`;

    const metadata = element("selected-metadata");
    metadata.replaceChildren();
    if (data.metadata)
    {
      const values = [
        ["Namespace", data.metadata.namespace],
        ["GPS topic", data.metadata.gpsTopic],
        ["GPS status", data.metadata.gpsStatus],
        ["Vehicle type", data.metadata.vehicleType],
        ["Generation", data.metadata.generation],
        ["Bridge session", data.metadata.bridgeSession],
        ["Control mode", data.metadata.controlMode],
        ["Controller", data.metadata.controllerId],
        ["API control", data.metadata.apiControl === null ? "Unknown" : data.metadata.apiControl ? "Enabled" : "Disabled"],
        ["Status detail", data.metadata.error || "Receiving telemetry"],
      ];
      for (const [label, value] of values)
      {
        const term        = document.createElement("dt");
        const description = document.createElement("dd");
        term.textContent        = label;
        description.textContent = value === null || value === undefined || value === "" ? "—" : String(value);
        metadata.append(term, description);
      }
    }
  }

  function renderCards()
  {
    const query = element("drone-search").value.toLowerCase().trim();
    let visible = 0;

    for (const [id, drone] of drones)
    {
      let card = cards.get(id);

      if (!card)
      {
        card           = document.createElement("button");
        card.type      = "button";
        card.className = "drone-card";
        card.innerHTML = `${droneIcon}<span><strong></strong><small></small></span><span class="drone-altitude"></span>`;
        card.addEventListener("click", () => selectDrone(id));
        cards.set(id, card);
      }

      const color = /^#[0-9a-f]{6}$/i.test(drone.data.color) ? drone.data.color : "#78e8c6";

      card.style.setProperty("--drone-color", color);
      card.querySelector("strong").textContent          = drone.data.name;
      card.querySelector("small").textContent           = drone.data.status;
      card.querySelector(".drone-altitude").textContent  = Number.isFinite(drone.data.altitude) ? `${drone.data.altitude.toFixed(0)} m` : "—";
      card.hidden                                       = !`${drone.data.name} ${id}`.toLowerCase().includes(query);
      card.dataset.stale                                 = String(!drone.data.positionValid);
      card.classList.toggle("selected", id === selectedId);
      card.setAttribute("aria-pressed", String(id === selectedId));
      visible += Number(!card.hidden);
    }

    for (const [id, card] of cards)
    {
      if (!drones.has(id))
      {
        card.remove();
        cards.delete(id);
      }
    }

    const list = element("drone-list");

    list.querySelector(".empty-state")?.remove();
    for (const card of cards.values())
    {
      if (card.parentElement !== list)
      {
        list.append(card);
      }
    }

    if (!visible)
    {
      const empty       = document.createElement("p");
      empty.className   = "empty-state";
      empty.textContent = drones.size ? "No matching vehicles." : "Waiting for vehicle telemetry…";
      list.append(empty);
    }

    element("fleet-count").textContent = String(drones.size);
    const live = Array.from(drones.values()).filter((drone) => drone.data.positionValid).length;
    element("fleet-state").textContent = `${live} positioned / ${drones.size} found`;
  }

  function interpolatedPosition(drone, result)
  {
    if (!drone.target)
    {
      return undefined;
    }
    const fraction = Math.min(1, (performance.now() - drone.updatedAt) / (1000 / config.telemetryHz));
    return Cesium.Cartesian3.lerp(drone.previous, drone.target, fraction, result || new Cesium.Cartesian3());
  }

  function createMapEntity(drone)
  {
    const color = Cesium.Color.fromCssColorString(/^#[0-9a-f]{6}$/i.test(drone.data.color) ? drone.data.color : "#78e8c6");

    drone.entity = viewer.entities.add({
      id:           `vehicle:${drone.data.id}`,
      name:         drone.data.name,
      position:     new Cesium.CallbackPositionProperty((time, result) => interpolatedPosition(drone, result), false),
      viewFrom:     new Cesium.Cartesian3(0, -800, 650),
      point:        { pixelSize: 9, color, outlineColor: Cesium.Color.fromCssColorString("#101b29"), outlineWidth: 3, disableDepthTestDistance: Number.POSITIVE_INFINITY },
      label:        {
        text:                     drone.data.name,
        font:                     "13px sans-serif",
        fillColor:                Cesium.Color.WHITE,
        showBackground:           true,
        backgroundColor:          Cesium.Color.fromCssColorString("#101b29").withAlpha(0.9),
        backgroundPadding:        new Cesium.Cartesian2(8, 5),
        pixelOffset:              new Cesium.Cartesian2(0, -28),
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
      },
    });

    drone.trailEntity = viewer.entities.add({
      id:       `trail:${drone.data.id}`,
      show:     element("trails-toggle").checked,
      polyline: {
        positions: new Cesium.CallbackProperty(() => drone.trail, false),
        width:     2,
        material:  color.withAlpha(0.65),
      },
    });
    drone.attitudeEntities = addAttitude(viewer, drone, interpolatedPosition);
  }

  function receiveTelemetry(message)
  {
    if (message.type !== "telemetry" || !Array.isArray(message.drones))
    {
      return;
    }

    lastMessage = Date.now();
    setMode(message.mode);
    if (message.mode !== "rosbridge")
    {
      connectionStatus(message.error ? "Telemetry issue" : "Connected", message.error ? "stale" : "connected");
    }
    showNotice("telemetry", message.error || null);

    const present = new Set();

    for (const data of message.drones)
    {
      if (typeof data.id !== "string")
      {
        continue;
      }
      data.positionValid = data.positionValid !== false && !data.stale &&
                           [data.longitude, data.latitude, data.altitude].every(Number.isFinite);

      present.add(data.id);
      let drone = drones.get(data.id);

      if (!drone)
      {
        drone = { data, trail: [], receivedAt: Date.now(), updatedAt: performance.now(), lastTrailAt: 0 };
        drones.set(data.id, drone);
      }

      const identityChanged = drone.data.metadata?.generation !== data.metadata?.generation ||
                              drone.data.metadata?.bridgeSession !== data.metadata?.bridgeSession;
      if (!data.positionValid || identityChanged)
      {
        drone.trail.length = 0;
        drone.target       = null;
        drone.previous     = null;
        drone.lastTrailAt  = 0;
        if (selectedId === data.id && isFollowing)
        {
          stopFollowing();
        }
      }
      drone.data       = data;
      drone.receivedAt = Date.now();

      if (viewer && data.positionValid)
      {
        const next = Cesium.Cartesian3.fromDegrees(data.longitude, data.latitude, data.altitude);

        drone.previous  = drone.target ? interpolatedPosition(drone) : Cesium.Cartesian3.clone(next);
        drone.target    = next;
        drone.updatedAt = performance.now();

        if (Date.now() - drone.lastTrailAt >= 1000)
        {
          drone.trail.push(Cesium.Cartesian3.clone(next));
          if (drone.trail.length > trailLimit)
          {
            drone.trail.shift();
          }
          drone.lastTrailAt = Date.now();
        }

        if (!drone.entity)
        {
          createMapEntity(drone);
        }
      }
      if (drone.entity)
      {
        drone.entity.show      = data.positionValid;
        drone.trailEntity.show = data.positionValid && element("trails-toggle").checked;
      }
    }

    for (const [id, drone] of drones)
    {
      if (!present.has(id))
      {
        if (selectedId === id)
        {
          stopFollowing();
        }
        if (viewer && drone.entity)
        {
          viewer.entities.remove(drone.entity);
          viewer.entities.remove(drone.trailEntity);
          for (const entity of drone.attitudeEntities || [])
          {
            viewer.entities.remove(entity);
          }
        }
        drones.delete(id);
      }
    }

    renderCards();
    if (!drones.has(selectedId) && drones.size)
    {
      selectDrone(drones.keys().next().value);
    }
    renderSelection();
  }

  async function initializeMap()
  {
    if (!window.Cesium)
    {
      throw new Error("Cesium is not installed. Run scripts/setup.sh to install the local map runtime.");
    }

    Cesium.Ion.defaultAccessToken = "";
    viewer = new Cesium.Viewer("cesium-map", {
      animation:            false,
      timeline:             false,
      baseLayer:            false,
      baseLayerPicker:      false,
      geocoder:             false,
      homeButton:           false,
      sceneModePicker:      false,
      navigationHelpButton: false,
      fullscreenButton:     false,
      selectionIndicator:   false,
      infoBox:              false,
      skyBox:               false,
      skyAtmosphere:        false,
      shouldAnimate:        true,
      targetFrameRate:      30,
    });

    // HKPD-derived sea geometry can sit below the WGS84 ellipsoid.
    // Hide the default ellipsoid so it does not cover the supplied map.
    viewer.scene.globe.show       = false;
    viewer.scene.backgroundColor = Cesium.Color.fromCssColorString("#0c1a2a");
    viewer.scene.fog.enabled     = false;
    if (viewer.scene.sun)
    {
      viewer.scene.sun.show = false;
    }
    if (viewer.scene.moon)
    {
      viewer.scene.moon.show = false;
    }
    viewer.resolutionScale       = Math.min(1, 1.5 / (window.devicePixelRatio || 1));

    // Compute a face normal in eye coordinates instead of interpolating the
    // source's shared corner normals. The mesh and geographic positions stay intact.
    flatShader = new Cesium.CustomShader({
      mode:               Cesium.CustomShaderMode.MODIFY_MATERIAL,
      lightingModel:      Cesium.LightingModel.PBR,
      fragmentShaderText: `
void fragmentMain(FragmentInput fsInput, inout czm_modelMaterial material)
{
  vec3 faceNormal    = cross(dFdx(fsInput.attributes.positionEC), dFdy(fsInput.attributes.positionEC));
  float normalLength = length(faceNormal);
  if (normalLength > 0.000001)
  {
    faceNormal /= normalLength;
    if (dot(faceNormal, material.normalEC) < 0.0)
    {
      faceNormal = -faceNormal;
    }
    material.normalEC = faceNormal;
  }
}`,
    });

    viewer.screenSpaceEventHandler.setInputAction((event) =>
    {
      const picked = viewer.scene.pick(event.position);
      const id     = picked?.id?.id;
      if (typeof id === "string" && id.startsWith("vehicle:"))
      {
        selectDrone(id.slice(8));
      }
      else if (typeof id === "string" && id.startsWith("attitude:"))
      {
        selectDrone(id.slice(9, id.lastIndexOf(":")));
      }
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK);

    viewer.scene.postRender.addEventListener(() =>
    {
      frameCount += 1;
      const elapsed = performance.now() - frameStart;
      if (elapsed >= 1000)
      {
        element("fps").textContent = `${Math.round(frameCount * 1000 / elapsed)} FPS`;
        frameCount                 = 0;
        frameStart                 = performance.now();
        const camera               = viewer.camera.positionCartographic;
        element("camera-coordinates").textContent = `${Cesium.Math.toDegrees(camera.latitude).toFixed(3)}° N / ${Cesium.Math.toDegrees(camera.longitude).toFixed(3)}° E`;
      }
    });

    harbourView(false);
    // Fetch the single local image independently of SMB tile metadata.
    loadBackground();
    // Wind preparation is independent of map tile requests and drone telemetry.
    import("./wind/controller.js?v=wind-3").then(({ WindController }) =>
    {
      if (!unloading)
      {
        windLayer = new WindController(viewer, config.wind, (metadata) =>
        {
          stopFollowing();
          element("view-name").textContent = metadata.simulation?.kind === "synthetic"
            ? "Hong Kong · simulated wind" : "Wind field coverage";
        });
      }
    }).catch((error) =>
    {
      element("wind-status").textContent = "The wind renderer could not start. Reload to retry.";
      console.error("Wind renderer:", error);
    });

    if (!config.tiles.available)
    {
      element("tile-status").textContent = "Dataset unavailable";
      showNotice("map", "The tile folder is unavailable. Mount the SMB share or set TILES_ROOT, then restart the backend.");
      return;
    }

    await loadMapLayer(element("quality-select").value);
  }

  function describeMapDetail(selection)
  {
    const descriptions = {
      overview: "Simple silhouettes for fast loading. Choose an adaptive mode for finer geometry.",
      96:       "Ultra-light overview meshes at a distance; nearby tiles refine as you zoom closer.",
      48:       "Balanced detail using the map's original refinement levels.",
      16:       "Finer geometry at longer distances, with more memory and loading work.",
    };

    element("detail-description").textContent = descriptions[selection];
  }

  async function loadMapLayer(selection)
  {
    if (!viewer || !config.tiles.available)
    {
      return;
    }

    const request    = ++mapRequest;
    const layer      = selection === "overview" ? "overview" : selection === "96" ? "light" : "adaptive";
    const errorLimit = layer === "overview" ? 96 : Number(selection);
    const layerUrls  = {
      overview: config.tiles.overviewUrl,
      light:    config.tiles.lightUrl,
      adaptive: config.tiles.tilesetUrl,
    };

    if (tileset && layer === activeLayer)
    {
      tileset.maximumScreenSpaceError = errorLimit;
      activeDetail                    = selection;
      describeMapDetail(selection);
      showNotice("layer", null);
      return;
    }

    element("tile-status").textContent = layer === "overview"
      ? "Loading ultra-light map"
      : layer === "light" ? "Loading light adaptive map" : "Loading adaptive map";
    element("tile-indicator").classList.remove("ready");

    try
    {
      const next = await Cesium.Cesium3DTileset.fromUrl(layerUrls[layer], {
        maximumScreenSpaceError:   errorLimit,
        cacheBytes:                (layer === "overview" ? 96 : 256) * bytesPerMB,
        maximumCacheOverflowBytes: (layer === "overview" ? 32 : 128) * bytesPerMB,
        dynamicScreenSpaceError:   layer !== "overview",
        loadSiblings:              false,
        cullRequestsWhileMoving:   true,
        preloadWhenHidden:         false,
        preloadFlightDestinations: false,
        customShader:              element("flat-faces-toggle").checked ? flatShader : undefined,
      });

      // A slower earlier request must never replace a more recent selection.
      if (request !== mapRequest)
      {
        next.destroy();
        return;
      }

      if (tileset)
      {
        viewer.scene.primitives.remove(tileset);
      }
      tileset       = next;
      activeLayer   = layer;
      activeDetail  = selection;
      residentTiles = 0;
      tileFailures  = 0;
      next.show     = element("map-toggle").checked;
      next.customShader = element("flat-faces-toggle").checked ? flatShader : undefined;

      describeMapDetail(selection);
      showNotice("layer", null);
      showNotice("tiles", null);
      trackTileLoading(next);
      viewer.scene.primitives.add(next);
      element("tile-status").textContent = next.show ? "Streaming visible tiles" : "Map layer hidden";
    }
    catch (error)
    {
      if (request !== mapRequest)
      {
        return;
      }
      element("quality-select").value   = activeDetail;
      element("tile-status").textContent = tileset ? "Previous map layer retained" : "Map unavailable";
      showNotice("layer", `Could not load the selected map layer. ${error.message}`);
      console.error(error);
    }
  }

  function trackTileLoading(layer)
  {
    layer.tileLoad.addEventListener(() =>
    {
      if (tileset === layer)
      {
        residentTiles += 1;
      }
    });
    layer.tileUnload.addEventListener(() =>
    {
      if (tileset === layer)
      {
        residentTiles = Math.max(0, residentTiles - 1);
      }
    });

    layer.loadProgress.addEventListener((pending, processing) =>
    {
      if (tileset !== layer)
      {
        return;
      }
      const busy = pending + processing > 0;
      element("tile-pending").textContent = String(pending + processing);
      element("tile-status").textContent = !layer.show ? "Map layer hidden" : tileFailures ? `${tileFailures} tile request(s) failed` : busy ? "Streaming visible tiles" : "Current view loaded";
      element("tile-indicator").classList.toggle("ready", !busy && !tileFailures);
    });
    layer.tileFailed.addEventListener((error) =>
    {
      if (tileset !== layer)
      {
        return;
      }
      tileFailures += 1;
      element("tile-status").textContent = `${tileFailures} tile request(s) failed`;
      showNotice("tiles", "Some map tiles failed to load. Check the tile server connection and reload this page to retry.");
      console.error("Tile request failed", error);
    });

  }

  function bindControls()
  {
    element("drone-search").addEventListener("input", renderCards);
    element("home-view").addEventListener("click", harbourView);
    element("fleet-view").addEventListener("click", () =>
    {
      if (!viewer || !drones.size)
      {
        return;
      }
      stopFollowing();
      const positions = Array.from(drones.values()).filter((drone) => drone.data.positionValid).map((drone) => drone.target).filter(Boolean);
      if (!positions.length)
      {
        return;
      }
      const sphere = Cesium.BoundingSphere.fromPoints(positions);
      viewer.camera.flyToBoundingSphere(sphere, { duration: 1, offset: new Cesium.HeadingPitchRange(0, -0.85, Math.max(1800, sphere.radius * 3.5)) });
    });
    element("follow-button").addEventListener("click", () =>
    {
      const drone = drones.get(selectedId);
      if (!viewer || !drone?.entity || !drone.data.positionValid)
      {
        return;
      }
      if (isFollowing)
      {
        stopFollowing();
      }
      else
      {
        viewer.trackedEntity                  = drone.entity;
        isFollowing                           = true;
        element("follow-button").textContent = "Stop following";
        element("follow-button").classList.add("active");
      }
    });
    element("map-toggle").addEventListener("change", (event) =>
    {
      if (tileset)
      {
        tileset.show = event.target.checked;
      }
      element("tile-status").textContent = !event.target.checked
        ? "Map layer hidden"
        : tileset?.tilesLoaded ? "Current view loaded" : "Streaming visible tiles";
      element("tile-indicator").classList.toggle("ready", event.target.checked && Boolean(tileset?.tilesLoaded));
    });
    element("background-toggle").addEventListener("change", (event) =>
    {
      if (backdrop)
      {
        backdrop.show = event.target.checked;
      }
    });
    element("region-view").addEventListener("click", () =>
    {
      if (!viewer || !regionBounds)
      {
        return;
      }
      stopFollowing();
      element("view-name").textContent = "Greater Hong Kong";
      viewer.camera.flyTo({
        destination: regionBounds,
        duration:    window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 1.2,
      });
    });
    element("trails-toggle").addEventListener("change", (event) =>
    {
      for (const drone of drones.values())
      {
        if (drone.trailEntity)
        {
          drone.trailEntity.show = event.target.checked && drone.data.positionValid;
        }
      }
    });
    element("quality-select").addEventListener("change", (event) =>
    {
      loadMapLayer(event.target.value);
    });
    element("flat-faces-toggle").addEventListener("change", (event) =>
    {
      if (tileset)
      {
        tileset.customShader = event.target.checked ? flatShader : undefined;
      }
    });
    window.addEventListener("beforeunload", () =>
    {
      unloading = true;
      telemetry?.destroy();
      windLayer?.destroy();
      viewer?.destroy();
      if (flatShader && !flatShader.isDestroyed())
      {
        flatShader.destroy();
      }
    });
  }

  async function start()
  {
    bindControls();
    try
    {
      const response = await fetch("/api/config");
      if (!response.ok)
      {
        throw new Error(`Configuration request failed (${response.status}).`);
      }
      config = await response.json();
      setMode("demo");
      element("dataset-size").textContent = config.tiles.available
        ? `${(config.tiles.totalBytes / 1e9).toFixed(2)} GB · ${config.tiles.sections.toLocaleString()} sections`
        : "Dataset not mounted";
      showNotice("config", config.error);
      const [{ TelemetryController }, { addAttitudeGlyph }] = await Promise.all([
        import("./telemetry/controller.js?v=orientation-1"),
        import("./telemetry/attitude.js?v=gps-3"),
      ]);
      addAttitude = addAttitudeGlyph;
      telemetry   = new TelemetryController(config, {
        onTelemetry: receiveTelemetry,
        onStatus:    connectionStatus,
        onError:     (message) => showNotice("connection", message),
        onMode:      (mode) =>
        {
          stopFollowing();
          setMode(mode);
        },
      });

      try
      {
        await initializeMap();
      }
      catch (error)
      {
        element("tile-status").textContent = "Map unavailable";
        showNotice("map", error.message);
        console.error(error);
      }

      setInterval(() =>
      {
        renderSelection();
        if (currentMode !== "rosbridge" && lastMessage && Date.now() - lastMessage > 3000)
        {
          connectionStatus("Telemetry stale", "stale");
          element("fleet-state").textContent = "Updates delayed";
        }
        if (tileset)
        {
          element("tiles-resident").textContent = residentTiles.toLocaleString();
          element("gpu-memory").textContent    = (tileset.totalMemoryUsageInBytes / bytesPerMB).toFixed(0);
        }
      }, 500);
    }
    catch (error)
    {
      connectionStatus("Backend unavailable", "stale");
      showNotice("config", `${error.message} Start the Python backend, then reload this page.`);
      element("tile-status").textContent = "Backend unavailable";
    }
  }

  start();
})();
