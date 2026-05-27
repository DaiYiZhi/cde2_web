/* CDE2 Dashboard frontend — app.js */

(function () {
  "use strict";
  const queryParams = new URLSearchParams(window.location.search);
  const isViewerMode = queryParams.get("viewer") === "1";
  if (isViewerMode) document.documentElement.classList.add("viewer-mode");

  // ---- State ----
  const state = {
    bodies: [],         // body metadata from init
    bodyState: {},      // idx -> current state
    bodyOrbit: {},      // idx -> current orbital elements
    simTime: 0,
    G: 1.0,
    projection: "xy",
    trails: {},         // idx -> [{x,y,z}]
    maxTrail: 300,
    trailSampleInterval: 1,
    historyCompactEnabled: true,
    historyNearAge: 300,
    historyMidAge: 3600,
    historyMidInterval: 10,
    historyFarInterval: 60,
    nextHistoryCompactT: 0,
    futureTrails: {},   // idx -> {points:[{t,x,y,z}]}
    futureHorizon: 86400,
    futureSamples: 720,
    futureRefresh: 3600,
    futureSmooth: true,
    futureAvailableHorizon: 0,
    futureSourceTime: 0,
    futureDt: 0,
    energyHistory: [],  // [{t, energy}]
    events: [],
    groupCollapsed: {},
    focusBodyIdx: null,
    referenceBodyIdx: null,
    viewExtentOverride: null,
    sceneDistanceUnit: "km",
    sortCol: null,
    sortAsc: true,
    filterText: "",
    ws: null,
  };

  const GROUP_COLORS = {
    star: "#ffd700", planet: "#58a6ff", dwarf_planet: "#c9d1d9", moon: "#a5d6ff",
    asteroid: "#d29922", kbo: "#79c0ff",
    ship: "#f778ba", probe: "#7ee787", debris: "#d2a8ff", unknown: "#8b949e",
  };

  // ---- DOM refs ----
  const $status = document.getElementById("ws-status");
  const $simTime = document.getElementById("sim-time");
  const $simInfo = document.getElementById("sim-info");
  const $search = document.getElementById("search");
  const $trailRange = document.getElementById("trail-length");
  const $trailInput = document.getElementById("trail-length-value");
  const $trailSampleRange = document.getElementById("trail-sample");
  const $trailSampleInput = document.getElementById("trail-sample-value");
  const $historyPoints = document.getElementById("history-points");
  const $historyCompactEnabled = document.getElementById("history-compact-enabled");
  const $historyNearAge = document.getElementById("history-near-age");
  const $historyMidAge = document.getElementById("history-mid-age");
  const $historyMidSample = document.getElementById("history-mid-sample");
  const $historyFarSample = document.getElementById("history-far-sample");
  const $historyCompactNow = document.getElementById("history-compact-now");
  const $historyClear = document.getElementById("history-clear");
  const $futureRange = document.getElementById("future-horizon");
  const $futureInput = document.getElementById("future-horizon-value");
  const $futureSamplesRange = document.getElementById("future-samples");
  const $futureSamplesInput = document.getElementById("future-samples-value");
  const $futureRefreshRange = document.getElementById("future-refresh");
  const $futureRefreshInput = document.getElementById("future-refresh-value");
  const $futureSmooth = document.getElementById("future-smooth");
  const $distanceUnit = document.getElementById("distance-unit");
  const $timeUnit = document.getElementById("time-unit");
  const $sceneDistanceUnit = document.getElementById("scene-distance-unit");
  const $spawnContainer = document.getElementById("spawn-container");
  const $spawnId = document.getElementById("spawn-id");
  const $spawnGroup = document.getElementById("spawn-group");
  const $spawnMode = document.getElementById("spawn-mode");
  const $spawnFrame = document.getElementById("spawn-frame");
  const $spawnRadius = document.getElementById("spawn-radius");
  const $spawnA = document.getElementById("spawn-a");
  const $spawnE = document.getElementById("spawn-e");
  const $spawnInc = document.getElementById("spawn-inc");
  const $spawnRaan = document.getElementById("spawn-raan");
  const $spawnArgp = document.getElementById("spawn-argp");
  const $spawnPhi = document.getElementById("spawn-phi");
  const $spawnTime = document.getElementById("spawn-time");
  const $spawnX = document.getElementById("spawn-x");
  const $spawnY = document.getElementById("spawn-y");
  const $spawnZ = document.getElementById("spawn-z");
  const $spawnVx = document.getElementById("spawn-vx");
  const $spawnVy = document.getElementById("spawn-vy");
  const $spawnVz = document.getElementById("spawn-vz");
  const $spawnCreate = document.getElementById("spawn-create");
  const $orbitFitAll = document.getElementById("orbit-fit-all");
  const $orbitPopout = document.getElementById("orbit-popout");
  const $tablePanel = document.getElementById("table-panel");
  const $chartsPanel = document.getElementById("charts-panel");
  const $mainSplitter = document.getElementById("main-splitter");
  const $tables = document.getElementById("body-tables");
  const $eventLog = document.getElementById("event-log");
  const $bodyMenu = document.createElement("div");
  $bodyMenu.id = "body-context-menu";
  $bodyMenu.innerHTML =
    '<button type="button" data-action="focus">聚焦视角</button>' +
    '<button type="button" data-action="reference">设置为参考系</button>';
  document.body.appendChild($bodyMenu);
  let menuBodyIdx = null;

  // ---- Charts ----
  const orbitCanvas = document.getElementById("orbit-chart");
  const orbitCtx = orbitCanvas.getContext("2d");
  const energyCtx = document.getElementById("energy-chart").getContext("2d");

  const orbitCamera = {
    yaw: 0,
    pitch: 0,
    zoom: 100,
    dragging: false,
    lastX: 0,
    lastY: 0,
  };
  const ORBIT_ZOOM_MIN = 0.000001;
  const ORBIT_ZOOM_MAX = 1000000000;
  const ORBIT_GRID_TARGET_PX = 88;
  const FUTURE_HORIZON_MAX = 31536000;
  const FUTURE_HORIZON_DEFAULT_VERSION = "2";
  const OLD_DEFAULT_FUTURE_HORIZON = 3600;
  const FUTURE_REFRESH_DEFAULT = 3600;
  const FUTURE_REFRESH_MIN = 60;
  const FUTURE_SAMPLES_MAX = 8192;
  const FUTURE_DRAW_POINTS_MAX = 4096;
  const FUTURE_DRAW_TOTAL_POINTS_MAX = 32000;
  const FUTURE_EXTENT_POINTS_PER_BODY = 128;
  const TABLE_RENDER_DEFER_MS = 350;
  const DISTANCE_UNIT_KM = {
    cm: 1.0e-5,
    m: 1.0e-3,
    km: 1,
    Mm: 1.0e3,
    Gm: 1.0e6,
    AU: 149597870.7,
  };
  const TIME_UNIT_SECONDS = {
    s: 1,
    min: 60,
    h: 3600,
    d: 86400,
    wk: 604800,
    mo: 2629800,
    yr: 31557600,
  };
  let tableRenderTimer = null;
  let tableInteractionUntil = 0;
  let splittingMain = false;
  let orbitRenderPending = false;
  let futureSettingsTimer = null;
  let spawnCounter = 1;
  let previousDistanceUnit = "km";
  let previousTimeUnit = "s";

  function requestOrbitChartUpdate() {
    if (orbitRenderPending) return;
    orbitRenderPending = true;
    requestAnimationFrame(function () {
      orbitRenderPending = false;
      updateOrbitChart();
    });
  }

  const energyChart = new Chart(energyCtx, {
    type: "line",
    data: { datasets: [{ label: "Energy", data: [], borderColor: "#f0883e", pointRadius: 0, borderWidth: 1 }] },
    options: {
      responsive: true, maintainAspectRatio: false,
      animation: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { type: "linear", grid: { color: "#30363d" }, ticks: { color: "#8b949e", font: { size: 10 } } },
        y: { grid: { color: "#30363d" }, ticks: { color: "#8b949e", font: { size: 10 } } },
      },
    },
  });

  // ---- Projection toggle ----
  document.querySelectorAll(".proj-toggle button").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll(".proj-toggle button").forEach(function (b) { b.classList.remove("active"); });
      btn.classList.add("active");
      state.projection = btn.dataset.proj;
      setOrbitPreset(state.projection);
      requestOrbitChartUpdate();
    });
  });
  if ($orbitFitAll) {
    $orbitFitAll.addEventListener("click", function () {
      state.focusBodyIdx = null;
      state.viewExtentOverride = null;
      orbitCamera.zoom = 100;
      requestTableRender(true);
      requestOrbitChartUpdate();
    });
  }
  if ($orbitPopout) {
    $orbitPopout.addEventListener("click", function () {
      window.open(location.origin + location.pathname + "?viewer=1", "cde2_orbit_viewer", "width=1100,height=760");
    });
  }

  orbitCanvas.addEventListener("pointerdown", function (e) {
    orbitCamera.dragging = true;
    orbitCamera.lastX = e.clientX;
    orbitCamera.lastY = e.clientY;
    orbitCanvas.classList.add("dragging");
    orbitCanvas.setPointerCapture(e.pointerId);
  });

  orbitCanvas.addEventListener("pointermove", function (e) {
    if (!orbitCamera.dragging) return;
    var dx = e.clientX - orbitCamera.lastX;
    var dy = e.clientY - orbitCamera.lastY;
    orbitCamera.lastX = e.clientX;
    orbitCamera.lastY = e.clientY;
    orbitCamera.yaw += dx * 0.008;
    orbitCamera.pitch = clamp(orbitCamera.pitch + dy * 0.008, -1.48, 1.48);
    requestOrbitChartUpdate();
  });

  function endOrbitDrag(e) {
    orbitCamera.dragging = false;
    orbitCanvas.classList.remove("dragging");
    if (e && orbitCanvas.hasPointerCapture(e.pointerId)) {
      orbitCanvas.releasePointerCapture(e.pointerId);
    }
  }

  orbitCanvas.addEventListener("pointerup", endOrbitDrag);
  orbitCanvas.addEventListener("pointercancel", endOrbitDrag);
  orbitCanvas.addEventListener("wheel", function (e) {
    e.preventDefault();
    orbitCamera.zoom = clamp(orbitCamera.zoom * Math.exp(-e.deltaY * 0.0016), ORBIT_ZOOM_MIN, ORBIT_ZOOM_MAX);
    requestOrbitChartUpdate();
  }, { passive: false });

  window.addEventListener("resize", requestOrbitChartUpdate);
  initLayoutControls();

  function selectedUnit(select, table, fallback) {
    var value = select && select.value;
    return table[value] != null ? value : fallback;
  }

  function selectedDistanceUnit() {
    return selectedUnit($distanceUnit, DISTANCE_UNIT_KM, "km");
  }

  function selectedSceneDistanceUnit() {
    return DISTANCE_UNIT_KM[state.sceneDistanceUnit] != null ? state.sceneDistanceUnit : "km";
  }

  function selectedTimeUnit() {
    return selectedUnit($timeUnit, TIME_UNIT_SECONDS, "s");
  }

  function selectedTimeSeconds() {
    return TIME_UNIT_SECONDS[selectedTimeUnit()] || 1;
  }

  function sceneKmPerRawUnit() {
    return DISTANCE_UNIT_KM[selectedSceneDistanceUnit()] || 1;
  }

  function displayKmPerUnit() {
    return DISTANCE_UNIT_KM[selectedDistanceUnit()] || 1;
  }

  function rawDistanceToDisplay(value) {
    return Number(value) * sceneKmPerRawUnit() / displayKmPerUnit();
  }

  function displayDistanceToRaw(value) {
    return Number(value) * displayKmPerUnit() / sceneKmPerRawUnit();
  }

  function rawVelocityToDisplay(value) {
    return rawDistanceToDisplay(value) * selectedTimeSeconds();
  }

  function displayVelocityToRaw(value) {
    return displayDistanceToRaw(value) / selectedTimeSeconds();
  }

  function rawAccelerationToDisplay(value) {
    var seconds = selectedTimeSeconds();
    return rawDistanceToDisplay(value) * seconds * seconds;
  }

  function rawTimeToDisplay(value) {
    return Number(value) / selectedTimeSeconds();
  }

  function displayTimeToRaw(value) {
    return Number(value) * selectedTimeSeconds();
  }

  function rawAngularMomentumToDisplay(value) {
    var distanceScale = sceneKmPerRawUnit() / displayKmPerUnit();
    return Number(value) * distanceScale * distanceScale * selectedTimeSeconds();
  }

  function unitInputText(value) {
    if (!isFinite(value)) return "";
    if (Math.abs(value) < 1.0e-12) return "0";
    return String(Number(value.toPrecision(8)));
  }

  function scaleNumberInput(input, factor) {
    if (!input || !isFinite(factor) || factor <= 0) return;
    var value = Number(input.value);
    if (!isFinite(value)) return;
    input.value = unitInputText(value * factor);
  }

  function convertSpawnInputsForUnitChange(oldDistance, oldTime, nextDistance, nextTime) {
    var oldDistanceKm = DISTANCE_UNIT_KM[oldDistance] || 1;
    var nextDistanceKm = DISTANCE_UNIT_KM[nextDistance] || oldDistanceKm;
    var oldTimeSeconds = TIME_UNIT_SECONDS[oldTime] || 1;
    var nextTimeSeconds = TIME_UNIT_SECONDS[nextTime] || oldTimeSeconds;
    var distanceFactor = oldDistanceKm / nextDistanceKm;
    var timeFactor = oldTimeSeconds / nextTimeSeconds;
    var velocityFactor = distanceFactor / timeFactor;
    [$spawnRadius, $spawnA, $spawnX, $spawnY, $spawnZ].forEach(function (input) {
      scaleNumberInput(input, distanceFactor);
    });
    scaleNumberInput($spawnTime, timeFactor);
    [$spawnVx, $spawnVy, $spawnVz].forEach(function (input) {
      scaleNumberInput(input, velocityFactor);
    });
  }

  function updateSimTimeLabel(ended) {
    if (!$simTime) return;
    if (!isFinite(state.simTime)) {
      $simTime.textContent = "t = --";
      return;
    }
    $simTime.textContent = "t = " + fmt(rawTimeToDisplay(state.simTime), 4) + " " + selectedTimeUnit() + (ended ? " [END]" : "");
  }

  function syncFutureTimeControlBounds() {
    var maxDisplay = rawTimeToDisplay(FUTURE_HORIZON_MAX);
    var horizonStep = Math.max(rawTimeToDisplay(60), 1.0e-9);
    var refreshMin = Math.max(rawTimeToDisplay(FUTURE_REFRESH_MIN), 1.0e-9);
    var refreshStep = refreshMin;
    if ($futureRange) {
      $futureRange.min = "0";
      $futureRange.max = unitInputText(maxDisplay);
      $futureRange.step = unitInputText(horizonStep);
    }
    if ($futureInput) {
      $futureInput.min = "0";
      $futureInput.max = unitInputText(maxDisplay);
      $futureInput.step = unitInputText(horizonStep);
    }
    if ($futureRefreshRange) {
      $futureRefreshRange.min = unitInputText(refreshMin);
      $futureRefreshRange.max = unitInputText(maxDisplay);
      $futureRefreshRange.step = unitInputText(refreshStep);
    }
    if ($futureRefreshInput) {
      $futureRefreshInput.min = unitInputText(refreshMin);
      $futureRefreshInput.max = unitInputText(maxDisplay);
      $futureRefreshInput.step = unitInputText(refreshStep);
    }
  }

  function syncFutureTimeControlValues() {
    syncFutureTimeControlBounds();
    var horizon = unitInputText(rawTimeToDisplay(state.futureHorizon));
    var refresh = unitInputText(rawTimeToDisplay(state.futureRefresh));
    if ($futureRange) $futureRange.value = horizon;
    if ($futureInput) $futureInput.value = horizon;
    if ($futureRefreshRange) $futureRefreshRange.value = refresh;
    if ($futureRefreshInput) $futureRefreshInput.value = refresh;
  }

  function syncTrailSampleControlBounds() {
    var maxDisplay = rawTimeToDisplay(FUTURE_HORIZON_MAX);
    var step = Math.max(rawTimeToDisplay(1), 1.0e-9);
    [$trailSampleRange, $trailSampleInput].forEach(function (input) {
      if (!input) return;
      input.min = "0";
      input.max = unitInputText(maxDisplay);
      input.step = unitInputText(step);
    });
  }

  function syncTrailSampleControlValues(activeSource) {
    syncTrailSampleControlBounds();
    var display = unitInputText(rawTimeToDisplay(state.trailSampleInterval));
    if ($trailSampleRange && activeSource !== "range") $trailSampleRange.value = display;
    if ($trailSampleInput && activeSource !== "input") $trailSampleInput.value = display;
  }

  function syncHistoryTimeControlValues(activeInput) {
    [
      [$historyNearAge, "near", state.historyNearAge],
      [$historyMidAge, "mid", state.historyMidAge],
      [$historyMidSample, "mid_sample", state.historyMidInterval],
      [$historyFarSample, "far_sample", state.historyFarInterval],
    ].forEach(function (entry) {
      var input = entry[0];
      if (!input || activeInput === input) return;
      input.value = unitInputText(rawTimeToDisplay(entry[2]));
    });
    if ($historyCompactEnabled) $historyCompactEnabled.checked = state.historyCompactEnabled;
  }

  function findDistanceUnitForKm(kmPerRaw) {
    if (!isFinite(kmPerRaw) || kmPerRaw <= 0) return null;
    var best = null;
    var bestErr = Infinity;
    Object.keys(DISTANCE_UNIT_KM).forEach(function (unit) {
      var target = DISTANCE_UNIT_KM[unit];
      var err = Math.abs(Math.log(kmPerRaw / target));
      if (err < bestErr) {
        bestErr = err;
        best = unit;
      }
    });
    return bestErr < 1.0e-8 ? best : null;
  }

  function applySceneUnitFromStream(msg) {
    if (!$sceneDistanceUnit || !msg || !msg.units) return;
    var sourceUnit = msg.units.position;
    var sourceKm = DISTANCE_UNIT_KM[sourceUnit];
    var scale = Number(msg.position_scale == null ? 1 : msg.position_scale);
    if (!isFinite(sourceKm) || !isFinite(scale) || scale <= 0) return;
    var inferred = findDistanceUnitForKm(sourceKm / scale);
    if (!inferred || !$sceneDistanceUnit.querySelector('option[value="' + inferred + '"]')) return;
    state.sceneDistanceUnit = inferred;
    $sceneDistanceUnit.value = inferred;
  }

  function initUnitControls() {
    if ($sceneDistanceUnit) {
      $sceneDistanceUnit.disabled = true;
      $sceneDistanceUnit.value = state.sceneDistanceUnit;
    }
    [
      [$distanceUnit, "cde2.distanceUnit", DISTANCE_UNIT_KM, "km"],
      [$timeUnit, "cde2.timeUnit", TIME_UNIT_SECONDS, "s"],
    ].forEach(function (entry) {
      var select = entry[0];
      var key = entry[1];
      var table = entry[2];
      var fallback = entry[3];
      if (!select) return;
      var stored = null;
      try {
        stored = localStorage.getItem(key);
      } catch (_err) {
        stored = null;
      }
      if (table[stored] != null) select.value = stored;
      else select.value = fallback;
      select.addEventListener("change", function () {
        var nextDistance = selectedDistanceUnit();
        var nextTime = selectedTimeUnit();
        if (select === $distanceUnit || select === $timeUnit) {
          convertSpawnInputsForUnitChange(previousDistanceUnit, previousTimeUnit, nextDistance, nextTime);
        }
        previousDistanceUnit = nextDistance;
        previousTimeUnit = nextTime;
        try {
          localStorage.setItem(key, select.value);
        } catch (_err) {
          // Local storage can be unavailable in restricted browser contexts.
        }
        syncFutureTimeControlValues();
        syncTrailSampleControlValues();
        syncHistoryTimeControlValues();
        updateSimTimeLabel(false);
        updateBodyCountLabel();
        requestTableRender(true);
        requestOrbitChartUpdate();
        updateEnergyChart();
      });
    });
    previousDistanceUnit = selectedDistanceUnit();
    previousTimeUnit = selectedTimeUnit();
    syncFutureTimeControlValues();
  }
  initUnitControls();

  function setTrailLength(value, activeSource) {
    var next = clamp(Math.round(Number(value) || state.maxTrail), 1, 20000);
    state.maxTrail = next;
    if ($trailRange && activeSource !== "range") $trailRange.value = String(clamp(next, Number($trailRange.min), Number($trailRange.max)));
    if ($trailInput && activeSource !== "input") $trailInput.value = String(next);
    try {
      localStorage.setItem("cde2.trailLength", String(next));
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    trimAllTrails();
    requestOrbitChartUpdate();
  }

  function storedNumber(key, fallback) {
    var stored = null;
    try {
      stored = localStorage.getItem(key);
    } catch (_err) {
      stored = null;
    }
    var parsed = Number(stored);
    return isFinite(parsed) ? parsed : fallback;
  }

  function trimAllTrails() {
    Object.keys(state.trails).forEach(function (key) {
      var trail = state.trails[key];
      if (trail && trail.length > state.maxTrail) {
        trail.splice(0, trail.length - state.maxTrail);
        refreshTrailSampleTime(trail);
      }
    });
    updateHistoryStats();
  }

  function totalHistoryPoints() {
    return Object.keys(state.trails).reduce(function (sum, key) {
      var trail = state.trails[key];
      return sum + (trail ? trail.length : 0);
    }, 0);
  }

  function updateHistoryStats() {
    if ($historyPoints) $historyPoints.textContent = totalHistoryPoints() + " pts";
  }

  function refreshTrailSampleTime(trail) {
    if (!trail) return;
    trail._lastSampleT = null;
    for (var i = trail.length - 1; i >= 0; i--) {
      if (trail[i] && trail[i].sampled !== false && trail[i].t != null) {
        trail._lastSampleT = Number(trail[i].t);
        return;
      }
    }
  }

  function setTrailSampleInterval(value, activeSource) {
    var parsed = Number(value);
    if (!isFinite(parsed)) parsed = state.trailSampleInterval;
    var next = clamp(parsed, 0, FUTURE_HORIZON_MAX);
    state.trailSampleInterval = next;
    syncTrailSampleControlValues(activeSource);
    try {
      localStorage.setItem("cde2.trailSampleInterval", String(next));
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    Object.keys(state.trails).forEach(function (key) {
      refreshTrailSampleTime(state.trails[key]);
    });
    requestOrbitChartUpdate();
  }

  function appendTrailPoint(trail, point) {
    if (!trail || !point) return;
    var currentT = Number(point.t);
    var interval = Number(state.trailSampleInterval) || 0;
    var last = trail.length ? trail[trail.length - 1] : null;
    if (last && isFinite(currentT) && isFinite(Number(last.t)) && currentT < Number(last.t) - 1.0e-9) {
      trail.length = 0;
      trail._lastSampleT = null;
      last = null;
    }
    if (!isFinite(currentT) || interval <= 0 || trail.length === 0) {
      point.sampled = true;
      trail.push(point);
      if (isFinite(currentT)) trail._lastSampleT = currentT;
      if (trail.length > state.maxTrail) {
        trail.splice(0, trail.length - state.maxTrail);
        refreshTrailSampleTime(trail);
      }
      return;
    }

    if (!isFinite(Number(trail._lastSampleT))) refreshTrailSampleTime(trail);
    var lastSampleT = Number(trail._lastSampleT);
    if (!isFinite(lastSampleT) || currentT - lastSampleT >= interval - 1.0e-9) {
      point.sampled = true;
      if (last && last.sampled === false) {
        trail[trail.length - 1] = point;
      } else {
        trail.push(point);
      }
      trail._lastSampleT = currentT;
    } else if (last && last.sampled === false) {
      point.sampled = false;
      trail[trail.length - 1] = point;
    } else {
      point.sampled = false;
      trail.push(point);
    }
    if (trail.length > state.maxTrail) {
      trail.splice(0, trail.length - state.maxTrail);
      refreshTrailSampleTime(trail);
    }
  }

  function compactTrailByAge(trail, now, force) {
    if (!trail || trail.length < 3 || (!force && !state.historyCompactEnabled)) return false;
    var nearAge = Math.max(0, Number(state.historyNearAge) || 0);
    var midAge = Math.max(nearAge, Number(state.historyMidAge) || nearAge);
    var midInterval = Math.max(0, Number(state.historyMidInterval) || 0);
    var farInterval = Math.max(0, Number(state.historyFarInterval) || 0);
    var out = [];
    var lastKeys = {};
    var changed = false;
    var tail = trail[trail.length - 1];

    function keepPoint(p) {
      out.push(p);
    }

    for (var i = 0; i < trail.length; i++) {
      var p = trail[i];
      if (!p) continue;
      if (p === tail || p.t == null || p.sampled === false) {
        keepPoint(p);
        continue;
      }
      var t = Number(p.t);
      if (!isFinite(t) || !isFinite(now) || now < t) {
        keepPoint(p);
        continue;
      }
      var age = now - t;
      var interval = 0;
      var region = "near";
      if (age > midAge) {
        interval = farInterval;
        region = "far";
      } else if (age > nearAge) {
        interval = midInterval;
        region = "mid";
      }
      if (interval <= 0) {
        keepPoint(p);
        continue;
      }
      var key = region + ":" + Math.floor(t / interval);
      if (lastKeys[region] !== key) {
        keepPoint(p);
        lastKeys[region] = key;
      } else {
        changed = true;
      }
    }
    if (changed) {
      trail.length = 0;
      Array.prototype.push.apply(trail, out);
      refreshTrailSampleTime(trail);
    }
    return changed;
  }

  function compactHistoryNow(force) {
    if (!force && !state.historyCompactEnabled) return;
    var now = Number(state.simTime) || 0;
    var changed = false;
    Object.keys(state.trails).forEach(function (key) {
      if (compactTrailByAge(state.trails[key], now, force)) changed = true;
    });
    trimAllTrails();
    if (changed) requestOrbitChartUpdate();
  }

  function maybeCompactHistory(now) {
    if (!state.historyCompactEnabled) return;
    var t = Number(now);
    if (!isFinite(t)) return;
    if (t + 1.0e-9 < state.nextHistoryCompactT) return;
    compactHistoryNow(false);
    var far = Math.max(1, Number(state.historyFarInterval) || 1);
    state.nextHistoryCompactT = t + Math.min(60, Math.max(5, far * 0.25));
  }

  function setHistoryNumber(input, key, storageKey) {
    if (!input) return;
    var raw = displayTimeToRaw(input.value);
    var value = Math.max(0, Number(raw) || 0);
    state[key] = value;
    try {
      localStorage.setItem(storageKey, String(value));
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    syncHistoryTimeControlValues();
    if (state.historyCompactEnabled) compactHistoryNow(true);
  }

  function clearHistoryTrails() {
    Object.keys(state.trails).forEach(function (key) {
      var trail = state.trails[key];
      if (trail) {
        trail.length = 0;
        trail._lastSampleT = null;
      }
    });
    updateHistoryStats();
    requestOrbitChartUpdate();
  }

  function initTrailControls() {
    var stored = null;
    var storedSample = null;
    var storedCompact = null;
    try {
      stored = localStorage.getItem("cde2.trailLength");
      storedSample = localStorage.getItem("cde2.trailSampleInterval");
      storedCompact = localStorage.getItem("cde2.historyCompactEnabled");
    } catch (_err) {
      stored = null;
      storedSample = null;
      storedCompact = null;
    }
    state.historyCompactEnabled = storedCompact == null ? true : storedCompact === "1";
    state.historyNearAge = storedNumber("cde2.historyNearAge", state.historyNearAge);
    state.historyMidAge = storedNumber("cde2.historyMidAge", state.historyMidAge);
    state.historyMidInterval = storedNumber("cde2.historyMidInterval", state.historyMidInterval);
    state.historyFarInterval = storedNumber("cde2.historyFarInterval", state.historyFarInterval);
    setTrailLength(stored || state.maxTrail);
    setTrailSampleInterval(storedSample != null ? storedSample : state.trailSampleInterval);
    syncHistoryTimeControlValues();
    if ($trailRange) {
      $trailRange.addEventListener("pointerdown", function () { markTableInteraction(900); });
      $trailRange.addEventListener("input", function () {
        markTableInteraction(900);
        setTrailLength($trailRange.value, "range");
      });
    }
    if ($trailInput) {
      $trailInput.addEventListener("focus", function () { markTableInteraction(1200); });
      $trailInput.addEventListener("change", function () {
        markTableInteraction(900);
        setTrailLength($trailInput.value, "input");
      });
      $trailInput.addEventListener("keydown", function (e) {
        markTableInteraction(900);
        if (e.key === "Enter") setTrailLength($trailInput.value, "input");
      });
    }
    if ($trailSampleRange) {
      $trailSampleRange.addEventListener("pointerdown", function () { markTableInteraction(900); });
      $trailSampleRange.addEventListener("input", function () {
        markTableInteraction(900);
        setTrailSampleInterval(displayTimeToRaw($trailSampleRange.value), "range");
      });
    }
    if ($trailSampleInput) {
      $trailSampleInput.addEventListener("focus", function () { markTableInteraction(1200); });
      $trailSampleInput.addEventListener("change", function () {
        markTableInteraction(900);
        setTrailSampleInterval(displayTimeToRaw($trailSampleInput.value), "input");
      });
      $trailSampleInput.addEventListener("keydown", function (e) {
        markTableInteraction(900);
        if (e.key === "Enter") setTrailSampleInterval(displayTimeToRaw($trailSampleInput.value), "input");
      });
    }
    if ($historyCompactEnabled) {
      $historyCompactEnabled.addEventListener("change", function () {
        markTableInteraction(900);
        state.historyCompactEnabled = Boolean($historyCompactEnabled.checked);
        try {
          localStorage.setItem("cde2.historyCompactEnabled", state.historyCompactEnabled ? "1" : "0");
        } catch (_err) {
          // Local storage can be unavailable in restricted browser contexts.
        }
        if (state.historyCompactEnabled) compactHistoryNow(true);
      });
    }
    if ($historyCompactNow) {
      $historyCompactNow.addEventListener("click", function () {
        markTableInteraction(900);
        compactHistoryNow(true);
      });
    }
    [
      [$historyNearAge, "historyNearAge", "cde2.historyNearAge"],
      [$historyMidAge, "historyMidAge", "cde2.historyMidAge"],
      [$historyMidSample, "historyMidInterval", "cde2.historyMidInterval"],
      [$historyFarSample, "historyFarInterval", "cde2.historyFarInterval"],
    ].forEach(function (entry) {
      var input = entry[0];
      if (!input) return;
      input.addEventListener("focus", function () { markTableInteraction(1200); });
      input.addEventListener("change", function () {
        markTableInteraction(900);
        setHistoryNumber(input, entry[1], entry[2]);
      });
      input.addEventListener("keydown", function (e) {
        markTableInteraction(900);
        if (e.key === "Enter") setHistoryNumber(input, entry[1], entry[2]);
      });
    });
    if ($historyClear) {
      $historyClear.addEventListener("click", function () {
        markTableInteraction(900);
        clearHistoryTrails();
      });
    }
    updateHistoryStats();
  }
  initTrailControls();

  function setFutureHorizon(value, activeSource) {
    var parsed = Number(value);
    if (!isFinite(parsed)) parsed = state.futureHorizon;
    var next = clamp(Math.round(parsed), 0, FUTURE_HORIZON_MAX);
    state.futureHorizon = next;
    var display = unitInputText(rawTimeToDisplay(next));
    if ($futureRange && activeSource !== "range") {
      $futureRange.value = display;
    }
    if ($futureInput && activeSource !== "input") $futureInput.value = display;
    try {
      localStorage.setItem("cde2.futureHorizon", String(next));
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    scheduleFutureSettingsCommand();
    requestOrbitChartUpdate();
  }

  function setFutureSamples(value, activeSource) {
    var parsed = Number(value);
    if (!isFinite(parsed)) parsed = state.futureSamples;
    var next = clamp(Math.round(parsed), 16, FUTURE_SAMPLES_MAX);
    state.futureSamples = next;
    if ($futureSamplesRange && activeSource !== "range") {
      $futureSamplesRange.value = String(clamp(next, Number($futureSamplesRange.min), Number($futureSamplesRange.max)));
    }
    if ($futureSamplesInput && activeSource !== "input") $futureSamplesInput.value = String(next);
    try {
      localStorage.setItem("cde2.futureSamples", String(next));
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    scheduleFutureSettingsCommand();
    requestOrbitChartUpdate();
  }

  function setFutureRefresh(value, activeSource) {
    var parsed = Number(value);
    if (!isFinite(parsed)) parsed = state.futureRefresh;
    if (!isFinite(parsed) || parsed <= 0) parsed = FUTURE_REFRESH_DEFAULT;
    var next = clamp(Math.round(parsed), FUTURE_REFRESH_MIN, FUTURE_HORIZON_MAX);
    state.futureRefresh = next;
    var display = unitInputText(rawTimeToDisplay(next));
    if ($futureRefreshRange && activeSource !== "range") {
      $futureRefreshRange.value = display;
    }
    if ($futureRefreshInput && activeSource !== "input") $futureRefreshInput.value = display;
    try {
      localStorage.setItem("cde2.futureRefresh", String(next));
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    scheduleFutureSettingsCommand();
  }

  function setFutureSmooth(value) {
    state.futureSmooth = Boolean(value);
    if ($futureSmooth) $futureSmooth.checked = state.futureSmooth;
    try {
      localStorage.setItem("cde2.futureSmooth", state.futureSmooth ? "1" : "0");
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    requestOrbitChartUpdate();
  }

  function scheduleFutureSettingsCommand() {
    if (futureSettingsTimer != null) clearTimeout(futureSettingsTimer);
    futureSettingsTimer = setTimeout(function () {
      futureSettingsTimer = null;
      sendFutureSettingsCommand();
    }, 180);
  }

  function sendFutureSettingsCommand() {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
    var samples = clamp(Math.round(state.futureSamples), 2, FUTURE_SAMPLES_MAX);
    var bodyCount = Math.max(1, state.bodies.length || 1);
    var refresh = state.futureHorizon > 0 ? Math.max(FUTURE_REFRESH_MIN, Number(state.futureRefresh) || FUTURE_REFRESH_DEFAULT) : 0;
    state.ws.send(JSON.stringify({
      type: "command",
      target: "streamer",
      command: "future_settings",
      future_horizon: state.futureHorizon,
      future_samples: samples,
      future_every: refresh,
      future_max_points: Math.min(500000, samples * bodyCount),
    }));
  }

  function initFutureControls() {
    var stored = null;
    var storedVersion = null;
    var storedSamples = null;
    var storedRefresh = null;
    var storedSmooth = null;
    try {
      stored = localStorage.getItem("cde2.futureHorizon");
      storedVersion = localStorage.getItem("cde2.futureHorizonDefaultVersion");
      storedSamples = localStorage.getItem("cde2.futureSamples");
      storedRefresh = localStorage.getItem("cde2.futureRefresh");
      storedSmooth = localStorage.getItem("cde2.futureSmooth");
    } catch (_err) {
      stored = null;
      storedVersion = null;
      storedSamples = null;
      storedRefresh = null;
      storedSmooth = null;
    }
    var initial = state.futureHorizon;
    if (stored != null && (storedVersion === FUTURE_HORIZON_DEFAULT_VERSION || Number(stored) !== OLD_DEFAULT_FUTURE_HORIZON)) {
      initial = stored;
    }
    syncFutureTimeControlBounds();
    setFutureHorizon(initial);
    try {
      localStorage.setItem("cde2.futureHorizonDefaultVersion", FUTURE_HORIZON_DEFAULT_VERSION);
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
    setFutureSamples(storedSamples != null ? storedSamples : state.futureSamples);
    setFutureRefresh(storedRefresh != null ? storedRefresh : state.futureRefresh);
    setFutureSmooth(storedSmooth == null ? state.futureSmooth : storedSmooth === "1");
    if ($futureRange) {
      $futureRange.addEventListener("pointerdown", function () { markTableInteraction(900); });
      $futureRange.addEventListener("input", function () {
        markTableInteraction(900);
        setFutureHorizon(displayTimeToRaw($futureRange.value), "range");
      });
    }
    if ($futureInput) {
      $futureInput.addEventListener("focus", function () { markTableInteraction(1200); });
      $futureInput.addEventListener("change", function () {
        markTableInteraction(900);
        setFutureHorizon(displayTimeToRaw($futureInput.value), "input");
      });
      $futureInput.addEventListener("keydown", function (e) {
        markTableInteraction(900);
        if (e.key === "Enter") setFutureHorizon(displayTimeToRaw($futureInput.value), "input");
      });
    }
    if ($futureSamplesRange) {
      $futureSamplesRange.addEventListener("pointerdown", function () { markTableInteraction(900); });
      $futureSamplesRange.addEventListener("input", function () {
        markTableInteraction(900);
        setFutureSamples($futureSamplesRange.value, "range");
      });
    }
    if ($futureSamplesInput) {
      $futureSamplesInput.addEventListener("focus", function () { markTableInteraction(1200); });
      $futureSamplesInput.addEventListener("change", function () {
        markTableInteraction(900);
        setFutureSamples($futureSamplesInput.value, "input");
      });
      $futureSamplesInput.addEventListener("keydown", function (e) {
        markTableInteraction(900);
        if (e.key === "Enter") setFutureSamples($futureSamplesInput.value, "input");
      });
    }
    if ($futureRefreshRange) {
      $futureRefreshRange.addEventListener("pointerdown", function () { markTableInteraction(900); });
      $futureRefreshRange.addEventListener("input", function () {
        markTableInteraction(900);
        setFutureRefresh(displayTimeToRaw($futureRefreshRange.value), "range");
      });
    }
    if ($futureRefreshInput) {
      $futureRefreshInput.addEventListener("focus", function () { markTableInteraction(1200); });
      $futureRefreshInput.addEventListener("change", function () {
        markTableInteraction(900);
        setFutureRefresh(displayTimeToRaw($futureRefreshInput.value), "input");
      });
      $futureRefreshInput.addEventListener("keydown", function (e) {
        markTableInteraction(900);
        if (e.key === "Enter") setFutureRefresh(displayTimeToRaw($futureRefreshInput.value), "input");
      });
    }
    if ($futureSmooth) {
      $futureSmooth.addEventListener("change", function () {
        setFutureSmooth($futureSmooth.checked);
      });
    }
  }
  initFutureControls();

  function spawnNumber(input, fallback) {
    var value = input ? Number(input.value) : fallback;
    return isFinite(value) ? value : fallback;
  }

  function spawnMode() {
    return ($spawnMode && $spawnMode.value) || "orbit";
  }

  function nextSpawnId() {
    do {
      spawnCounter += 1;
    } while (state.bodies.some(function (body) { return body.id === "probe_" + spawnCounter; }));
    return "probe_" + spawnCounter;
  }

  function primaryBodyIdx() {
    if (!state.bodies.length) return -1;
    var idx = Number(state.bodies[0].idx);
    return isFinite(idx) ? idx : -1;
  }

  function selectedSpawnFrameKind() {
    return ($spawnFrame && $spawnFrame.value) || "primary";
  }

  function selectedSpawnFrameIndex() {
    var frame = selectedSpawnFrameKind();
    if (frame === "primary") return primaryBodyIdx();
    if (frame === "reference") {
      var referenceMeta = bodyMetaByIdx(state.referenceBodyIdx);
      var referenceIdx = referenceMeta ? Number(referenceMeta.idx) : NaN;
      return isFinite(referenceIdx) ? referenceIdx : -1;
    }
    if (frame === "focus") {
      var focusMeta = bodyMetaByIdx(state.focusBodyIdx);
      var focusIdx = focusMeta ? Number(focusMeta.idx) : NaN;
      return isFinite(focusIdx) ? focusIdx : -1;
    }
    return -1;
  }

  function validateSpawnFrame(frameIdx) {
    var frame = selectedSpawnFrameKind();
    if (frame === "reference" && frameIdx < 0) {
      throw new Error("Frame is reference, but no reference body is set");
    }
    if (frame === "focus" && frameIdx < 0) {
      throw new Error("Frame is focus, but no focused body is set");
    }
    if (frame === "primary" && frameIdx < 0) {
      throw new Error("Frame is primary, but no primary body is available");
    }
    if (spawnMode() === "orbit" && frame === "inertial") {
      throw new Error("elements mode needs a body frame; choose reference, focus, or primary");
    }
    if (spawnMode() === "orbit" && frameIdx < 0) {
      throw new Error("elements mode needs a valid central body frame");
    }
  }

  function degToRad(degrees) {
    return degrees * Math.PI / 180;
  }

  function positiveBodyMass(idx) {
    var body = state.bodyState[idx];
    var meta = bodyMetaByIdx(idx);
    var mass = Number(body && body.m != null ? body.m : (meta && meta.m));
    return isFinite(mass) && mass > 0 ? mass : 0;
  }

  function positiveBodyRadius(idx) {
    var body = state.bodyState[idx];
    var meta = bodyMetaByIdx(idx);
    var radius = Number(body && body.r != null ? body.r : (meta && meta.r));
    return isFinite(radius) && radius > 0 ? radius : 0;
  }

  function solveKeplerEllipse(meanAnomaly, eccentricity) {
    var twoPi = Math.PI * 2;
    var M = ((meanAnomaly % twoPi) + twoPi) % twoPi;
    var E = eccentricity < 0.8 ? M : Math.PI;
    for (var n = 0; n < 12; n++) {
      var f = E - eccentricity * Math.sin(E) - M;
      var fp = 1 - eccentricity * Math.cos(E);
      if (Math.abs(fp) < 1.0e-14) break;
      var dE = f / fp;
      E -= dE;
      if (Math.abs(dE) < 1.0e-12) break;
    }
    return E;
  }

  function eccentricAnomalyFromTrue(trueAnomaly, eccentricity) {
    var cosNu = Math.cos(trueAnomaly);
    var sinNu = Math.sin(trueAnomaly);
    var denom = 1 + eccentricity * cosNu;
    if (Math.abs(denom) < 1.0e-15) return Math.PI;
    var root = Math.sqrt(Math.max(0, 1 - eccentricity * eccentricity));
    return Math.atan2(root * sinNu / denom, (eccentricity + cosNu) / denom);
  }

  function rotatePerifocal(x, y, inc, raan, argp) {
    var cosO = Math.cos(raan);
    var sinO = Math.sin(raan);
    var cosI = Math.cos(inc);
    var sinI = Math.sin(inc);
    var cosW = Math.cos(argp);
    var sinW = Math.sin(argp);
    return {
      x: (cosO * cosW - sinO * sinW * cosI) * x + (-cosO * sinW - sinO * cosW * cosI) * y,
      y: (sinO * cosW + cosO * sinW * cosI) * x + (-sinO * sinW + cosO * cosW * cosI) * y,
      z: (sinW * sinI) * x + (cosW * sinI) * y,
    };
  }

  function orbitalElementsToState(frameIdx) {
    if (frameIdx < 0) {
      throw new Error("orbit mode needs a central frame");
    }
    var centralMass = positiveBodyMass(frameIdx);
    var mu = Number(state.G || 0) * centralMass;
    if (!isFinite(mu) || mu <= 0) {
      throw new Error("central body has no positive GM");
    }
    var a = displayDistanceToRaw(spawnNumber($spawnA, 0));
    var e = spawnNumber($spawnE, 0);
    if (!isFinite(a) || a <= 0) throw new Error("a must be positive");
    if (!isFinite(e) || e < 0 || e >= 1) throw new Error("e must be in [0, 1)");
    var centralRadius = positiveBodyRadius(frameIdx);
    var periapsis = a * (1 - e);
    if (centralRadius > 0 && periapsis <= centralRadius) {
      throw new Error(
        "periapsis is inside " + bodyName(frameIdx) +
        "; q must be > " + fmt(rawDistanceToDisplay(centralRadius), 5) + " " + selectedDistanceUnit()
      );
    }

    var inc = degToRad(spawnNumber($spawnInc, 0));
    var raan = degToRad(spawnNumber($spawnRaan, 0));
    var argp = degToRad(spawnNumber($spawnArgp, 0));
    var phi = degToRad(spawnNumber($spawnPhi, 0));
    var elapsed = displayTimeToRaw(spawnNumber($spawnTime, 0));
    var n = Math.sqrt(mu / (a * a * a));
    var E0 = eccentricAnomalyFromTrue(phi, e);
    var M0 = E0 - e * Math.sin(E0);
    var E = solveKeplerEllipse(M0 + n * elapsed, e);
    var cosE = Math.cos(E);
    var sinE = Math.sin(E);
    var root = Math.sqrt(Math.max(0, 1 - e * e));
    var denom = Math.max(1.0e-15, 1 - e * cosE);
    var xOrb = a * (cosE - e);
    var yOrb = a * root * sinE;
    var vxOrb = -a * n * sinE / denom;
    var vyOrb = a * n * root * cosE / denom;
    var r = rotatePerifocal(xOrb, yOrb, inc, raan, argp);
    var v = rotatePerifocal(vxOrb, vyOrb, inc, raan, argp);
    return { x: r.x, y: r.y, z: r.z, vx: v.x, vy: v.y, vz: v.z };
  }

  function spawnStateVector(frameIdx) {
    if (spawnMode() === "orbit") {
      return orbitalElementsToState(frameIdx);
    }
    return {
      x: displayDistanceToRaw(spawnNumber($spawnX, 0)),
      y: displayDistanceToRaw(spawnNumber($spawnY, 0)),
      z: displayDistanceToRaw(spawnNumber($spawnZ, 0)),
      vx: displayVelocityToRaw(spawnNumber($spawnVx, 0)),
      vy: displayVelocityToRaw(spawnNumber($spawnVy, 0)),
      vz: displayVelocityToRaw(spawnNumber($spawnVz, 0)),
    };
  }

  function pushCommandEvent(ok, command, error) {
    state.events.push({ type: "command_ack", ok: ok, command: command, error: error });
    renderEvents();
  }

  function sendAddBodyCommand() {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
    var rawId = ($spawnId && $spawnId.value.trim()) || nextSpawnId();
    var group = ($spawnGroup && $spawnGroup.value) || "probe";
    var frameIdx = selectedSpawnFrameIndex();
    var frameMode = selectedSpawnFrameKind();
    var frameMeta = bodyMetaByIdx(frameIdx);
    var vector;
    try {
      validateSpawnFrame(frameIdx);
      vector = spawnStateVector(frameIdx);
    } catch (err) {
      pushCommandEvent(false, "add_body", err.message || String(err));
      return;
    }
    state.ws.send(JSON.stringify({
      type: "command",
      target: "streamer",
      command: "add_body",
      body_id: rawId,
      display_name: rawId,
      group: group,
      frame_mode: frameMode,
      frame_idx: frameIdx,
      frame_body_id: frameMeta ? frameMeta.id : null,
      radius: Math.max(0, displayDistanceToRaw(spawnNumber($spawnRadius, 0.02))),
      x: vector.x,
      y: vector.y,
      z: vector.z,
      vx: vector.vx,
      vy: vector.vy,
      vz: vector.vz,
    }));
    if ($spawnId) $spawnId.value = nextSpawnId();
  }

  function initSpawnControls() {
    if (!$spawnCreate) return;
    if ($spawnMode && $spawnContainer) {
      $spawnContainer.dataset.mode = spawnMode();
      $spawnMode.addEventListener("change", function () {
        $spawnContainer.dataset.mode = spawnMode();
      });
    }
    $spawnCreate.addEventListener("click", sendAddBodyCommand);
    [$spawnId, $spawnRadius, $spawnA, $spawnE, $spawnInc, $spawnRaan, $spawnArgp, $spawnPhi, $spawnTime, $spawnX, $spawnY, $spawnZ, $spawnVx, $spawnVy, $spawnVz].forEach(function (input) {
      if (!input) return;
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter") sendAddBodyCommand();
      });
    });
  }
  initSpawnControls();

  function initLayoutControls() {
    var storedViewerWidth = null;
    try {
      storedViewerWidth = localStorage.getItem("cde2.viewerWidth");
    } catch (_err) {
      storedViewerWidth = null;
    }
    if (storedViewerWidth) applyViewerWidth(Number(storedViewerWidth));

    if (!$mainSplitter) return;
    $mainSplitter.addEventListener("pointerdown", function (e) {
      splittingMain = true;
      $mainSplitter.classList.add("dragging");
      $mainSplitter.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    $mainSplitter.addEventListener("pointermove", function (e) {
      if (!splittingMain) return;
      var mainRect = document.querySelector("main").getBoundingClientRect();
      var width = clamp(((mainRect.right - e.clientX) / Math.max(1, mainRect.width)) * 100, 22, 82);
      applyViewerWidth(width);
      requestOrbitChartUpdate();
    });
    function endSplit(e) {
      if (!splittingMain) return;
      splittingMain = false;
      $mainSplitter.classList.remove("dragging");
      if (e && $mainSplitter.hasPointerCapture(e.pointerId)) $mainSplitter.releasePointerCapture(e.pointerId);
    }
    $mainSplitter.addEventListener("pointerup", endSplit);
    $mainSplitter.addEventListener("pointercancel", endSplit);
  }

  function applyViewerWidth(width) {
    var next = clamp(Number(width) || 40, 22, 82);
    document.documentElement.style.setProperty("--viewer-width", next.toFixed(1) + "%");
    try {
      localStorage.setItem("cde2.viewerWidth", String(next));
    } catch (_err) {
      // Local storage can be unavailable in restricted browser contexts.
    }
  }

  // ---- Search ----
  $search.addEventListener("input", function () {
    state.filterText = $search.value.toLowerCase();
    requestTableRender(true);
  });

  $tables.addEventListener("contextmenu", function (e) {
    var row = e.target.closest(".body-row");
    if (!row) return;
    e.preventDefault();
    menuBodyIdx = Number(row.dataset.bodyIdx);
    if (!isFinite(menuBodyIdx)) return;
    showBodyMenu(e.clientX, e.clientY);
  });

  $bodyMenu.addEventListener("click", function (e) {
    var button = e.target.closest("button[data-action]");
    if (!button || menuBodyIdx == null) return;
    if (button.dataset.action === "focus") {
      state.focusBodyIdx = menuBodyIdx;
      fitOrbitToBody(menuBodyIdx);
    } else if (button.dataset.action === "reference") {
      state.referenceBodyIdx = menuBodyIdx;
      if (state.focusBodyIdx != null) {
        fitOrbitToBody(state.focusBodyIdx);
      } else {
        state.viewExtentOverride = null;
      }
      if ($spawnFrame) $spawnFrame.value = "reference";
    }
    hideBodyMenu();
    requestTableRender(true);
    requestOrbitChartUpdate();
  });

  document.addEventListener("click", hideBodyMenu);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") hideBodyMenu();
  });
  window.addEventListener("resize", hideBodyMenu);
  $tablePanel.addEventListener("scroll", function () {
    markTableInteraction(650);
    hideBodyMenu();
  });
  $tablePanel.addEventListener("wheel", function () { markTableInteraction(650); }, { passive: true });
  $tablePanel.addEventListener("pointerdown", function () { markTableInteraction(900); });

  // ---- WebSocket ----
  function connect() {
    var ws = new WebSocket("ws://" + location.host + "/ws");
    ws.onopen = function () {
      $status.textContent = "connected";
      $status.className = "status connected";
      sendFutureSettingsCommand();
    };
    ws.onclose = function () {
      $status.textContent = "disconnected";
      $status.className = "status disconnected";
      setTimeout(connect, 2000);
    };
    ws.onmessage = function (e) {
      var msg = JSON.parse(e.data);
      handleMessage(msg);
    };
    state.ws = ws;
  }

  // ---- Message handler ----
  function handleMessage(msg) {
    if (msg.type === "init") {
      applySceneUnitFromStream(msg);
      var hadBodies = state.bodies.length > 0;
      var previousFocus = state.focusBodyIdx;
      var previousReference = state.referenceBodyIdx;
      var previousTrails = state.trails;
      var previousBodyState = state.bodyState;
      var previousBodyOrbit = state.bodyOrbit;
      var nextTrails = {};
      var nextBodyState = {};
      var nextBodyOrbit = {};
      state.bodies = msg.bodies;
      state.G = msg.G || 1.0;
      state.futureTrails = {};
      state.futureAvailableHorizon = 0;
      state.futureSourceTime = 0;
      state.futureDt = 0;
      if (!hadBodies) {
        state.energyHistory = [];
        state.events = [];
      }
      var nextFocus = msg.bodies.find(function (b) { return sameBodyIndex(b.idx, previousFocus); });
      var nextReference = msg.bodies.find(function (b) { return sameBodyIndex(b.idx, previousReference); });
      state.focusBodyIdx = nextFocus ? Number(nextFocus.idx) : null;
      state.referenceBodyIdx = nextReference ? Number(nextReference.idx) : null;
      state.viewExtentOverride = null;
      msg.bodies.forEach(function (b) {
        nextTrails[b.idx] = previousTrails[b.idx] || [];
        nextBodyState[b.idx] = Object.assign({
          idx: b.idx,
          id: b.id,
          display_name: b.id,
          m: b.m || 0,
          r: b.r || 0,
          tags: b.tags || {},
          group: b.group || (b.tags && b.tags.group) || "unknown",
        }, previousBodyState[b.idx] || {});
        if (previousBodyOrbit[b.idx]) nextBodyOrbit[b.idx] = previousBodyOrbit[b.idx];
      });
      state.trails = nextTrails;
      state.bodyState = nextBodyState;
      state.bodyOrbit = nextBodyOrbit;
      state.nextHistoryCompactT = 0;
      updateHistoryStats();
      updateBodyCountLabel();
      scheduleFutureSettingsCommand();
      if (!hadBodies) {
        requestTableRender(true);
      }
    } else if (msg.type === "state") {
      state.simTime = msg.t;
      updateSimTimeLabel(false);
      msg.bodies.forEach(function (b) {
        ensureBodyMetadataFromState(b);
        state.bodyState[b.idx] = b;
        if (b.orbit) {
          state.bodyOrbit[b.idx] = b.orbit;
        }
        // trail
        if (!state.trails[b.idx]) state.trails[b.idx] = [];
        var trail = state.trails[b.idx];
        var trailPoint = point3D(b);
        trailPoint.t = msg.t;
        appendTrailPoint(trail, trailPoint);
      });
      maybeCompactHistory(msg.t);
      updateHistoryStats();
      if (msg.energy != null) {
        state.energyHistory.push({ t: msg.t, energy: msg.energy });
        if (state.energyHistory.length > 500) state.energyHistory.shift();
      }
      requestTableRender(false);
      requestOrbitChartUpdate();
      updateEnergyChart();
    } else if (msg.type === "collision") {
      state.events.push(msg);
      renderEvents();
    } else if (msg.type === "future_trails") {
      handleFutureTrails(msg);
    } else if (msg.type === "command_ack") {
      state.events.push(msg);
      renderEvents();
    } else if (msg.type === "end") {
      state.simTime = msg.t;
      updateSimTimeLabel(true);
    }
  }

  function updateBodyCountLabel() {
    $simInfo.textContent = state.bodies.length + " bodies | G=" + state.G + " | " + selectedDistanceUnit() + "/" + selectedTimeUnit();
  }

  function ensureBodyMetadataFromState(b) {
    if (b == null || b.idx == null) return;
    var existing = bodyMetaByIdx(b.idx);
    if (existing) {
      if (b.r != null) existing.r = b.r;
      if (b.tags && !existing.tags) existing.tags = b.tags;
      return;
    }
    var tags = b.tags && typeof b.tags === "object" ? b.tags : {};
    var id = b.display_name || b.id || ("body " + b.idx);
    state.bodies.push({
      id: id,
      idx: b.idx,
      m: b.m || 0,
      r: b.r || 0,
      tags: tags,
      group: tags.group || classifyBody(b.m || 0, tags),
    });
    state.bodies.sort(function (a, c) { return a.idx - c.idx; });
    if (!state.trails[b.idx]) state.trails[b.idx] = [];
    updateBodyCountLabel();
  }

  function handleFutureTrails(msg) {
    var next = {};
    (msg.trails || []).forEach(function (trail) {
      var idx = Number(trail.idx != null ? trail.idx : (trail.source_index != null ? trail.source_index : trail.sourceIndex));
      var id = trail.id || trail.body_id || trail.bodyId;
      if (!isFinite(idx) && id) {
        var matched = state.bodies.find(function (body) { return sameBodyId(body.id, id); });
        if (matched) idx = matched.idx;
      }
      if (!isFinite(idx)) return;
      var points = (trail.points || []).map(normalizeFuturePoint).filter(Boolean);
      next[idx] = {
        id: id || bodyName(idx),
        kind: trail.kind || "prediction",
        points: points,
      };
    });
    state.futureTrails = next;
    state.futureAvailableHorizon = Number(msg.horizon) || 0;
    state.futureDt = Number(msg.dt) || 0;
    var sourceTime = Number(msg.t0 != null ? msg.t0 : msg.t);
    state.futureSourceTime = isFinite(sourceTime) ? sourceTime : state.simTime;
    requestOrbitChartUpdate();
  }

  function normalizeFuturePoint(point) {
    if (Array.isArray(point)) {
      if (point.length >= 4) {
        return {
          t: Number(point[0]) || 0,
          x: Number(point[1]) || 0,
          y: Number(point[2]) || 0,
          z: Number(point[3]) || 0,
        };
      }
      if (point.length >= 3) {
        return { t: null, x: Number(point[0]) || 0, y: Number(point[1]) || 0, z: Number(point[2]) || 0 };
      }
      return null;
    }
    if (!point || typeof point !== "object") return null;
    var pos = point.position || point.pos;
    if (Array.isArray(pos) && pos.length >= 3) {
      return {
        t: Number(point.t != null ? point.t : point.time) || 0,
        x: Number(pos[0]) || 0,
        y: Number(pos[1]) || 0,
        z: Number(pos[2]) || 0,
      };
    }
    return {
      t: Number(point.t != null ? point.t : point.time) || 0,
      x: Number(point.x) || 0,
      y: Number(point.y) || 0,
      z: Number(point.z) || 0,
    };
  }

  function point3D(b) {
    return { x: b.x || 0, y: b.y || 0, z: b.z || 0 };
  }

  function escapeHtml(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function bodyName(idx) {
    var found = state.bodies.find(function (body) { return sameBodyIndex(body.idx, idx); });
    return found ? found.id : "body " + idx;
  }

  function bodyMetaByIdx(idx) {
    return state.bodies.find(function (body) { return sameBodyIndex(body.idx, idx); }) || null;
  }

  function sameBodyIndex(a, b) {
    if (a == null || b == null || a === "" || b === "") return false;
    var aa = Number(a);
    var bb = Number(b);
    return isFinite(aa) && isFinite(bb) && aa === bb;
  }

  function normalizeBodyId(value) {
    return String(value || "").toLowerCase().replace(/\s+/g, "_");
  }

  function sameBodyId(a, b) {
    var aa = normalizeBodyId(a);
    var bb = normalizeBodyId(b);
    return aa !== "" && bb !== "" && aa === bb;
  }

  function showBodyMenu(x, y) {
    $bodyMenu.classList.add("open");
    var rect = $bodyMenu.getBoundingClientRect();
    var left = Math.min(x, window.innerWidth - rect.width - 8);
    var top = Math.min(y, window.innerHeight - rect.height - 8);
    $bodyMenu.style.left = Math.max(8, left) + "px";
    $bodyMenu.style.top = Math.max(8, top) + "px";
  }

  function hideBodyMenu() {
    $bodyMenu.classList.remove("open");
    menuBodyIdx = null;
  }

  // ---- Grouping (client-side mirror of Python grouping.py) ----
  function classifyBody(m, tags) {
    if (tags && tags.group) return tags.group;
    if (m <= 0) return "probe";
    if (m >= 1e28) return "star";
    if (m >= 1e22) return "planet";
    if (m >= 1e18) return "moon";
    return "debris";
  }

  function getBodyGroups() {
    var groups = {};
    state.bodies.forEach(function (meta) {
      var s = state.bodyState[meta.idx] || {};
      var m = s.m != null ? s.m : (meta.m || 0);
      var g = classifyBody(m, meta.tags);
      if (!groups[g]) groups[g] = [];
      groups[g].push(meta);
    });
    return groups;
  }

  // ---- Rendering tables ----
  var GROUP_ORDER = ["star", "planet", "dwarf_planet", "moon", "asteroid", "kbo", "ship", "probe", "debris", "unknown"];
  var GROUP_LABELS = {
    star: "恒星 Star", planet: "行星 Planet", dwarf_planet: "矮行星 Dwarf Planet", moon: "卫星 Moon",
    asteroid: "小行星 Asteroid", kbo: "柯伊伯带 KBO",
    ship: "飞船 Ship", probe: "探测器 Probe", debris: "碎片 Debris", unknown: "未知",
  };

  function fmt(v, digits) {
    if (v == null || isNaN(v)) return "--";
    if (Math.abs(v) < 1e-15) return "0";
    if (Math.abs(v) >= 1e4 || (Math.abs(v) < 1e-2 && v !== 0)) return v.toExponential(digits || 3);
    return v.toFixed(digits || 4);
  }

  function fmtDistance(v, digits) {
    return fmt(rawDistanceToDisplay(v), digits || 4);
  }

  function fmtVelocity(v, digits) {
    return fmt(rawVelocityToDisplay(v), digits || 4);
  }

  function fmtAcceleration(v, digits) {
    return fmt(rawAccelerationToDisplay(v), digits || 4);
  }

  function fmtTime(v, digits) {
    return fmt(rawTimeToDisplay(v), digits || 4);
  }

  function fmtAngle(v, digits) {
    return fmt(Number(v) * 180 / Math.PI, digits || 4);
  }

  function fmtAngularMomentum(v, digits) {
    return fmt(rawAngularMomentumToDisplay(v), digits || 4);
  }

  function unitSuffix(kind) {
    var d = selectedDistanceUnit();
    var t = selectedTimeUnit();
    if (kind === "distance") return d;
    if (kind === "velocity") return d + "/" + t;
    if (kind === "acceleration") return d + "/" + t + "^2";
    if (kind === "time") return t;
    if (kind === "angle") return "deg";
    if (kind === "angularMomentum") return d + "^2/" + t;
    return "";
  }

  function columnLabel(col) {
    var suffix = col.unit ? unitSuffix(col.unit) : "";
    return suffix ? col.label + " " + suffix : col.label;
  }

  var COLS = [
    { key: "name", label: "Name", group: null, fmt: function (_v, m) { return m.id; } },
    { key: "m", label: "Mass", group: "基础", fmt: function (v) { return fmt(v, 3); } },
    { key: "r", label: "Radius", group: "基础", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "x", label: "x", group: "Pos", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "y", label: "y", group: "Pos", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "z", label: "z", group: "Pos", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "vx", label: "vx", group: "Vel", unit: "velocity", fmt: function (v) { return fmtVelocity(v, 4); } },
    { key: "vy", label: "vy", group: "Vel", unit: "velocity", fmt: function (v) { return fmtVelocity(v, 4); } },
    { key: "vz", label: "vz", group: "Vel", unit: "velocity", fmt: function (v) { return fmtVelocity(v, 4); } },
    { key: "ax", label: "a.x", group: "Acceleration", unit: "acceleration", fmt: function (v) { return fmtAcceleration(v, 4); } },
    { key: "ay", label: "a.y", group: "Acceleration", unit: "acceleration", fmt: function (v) { return fmtAcceleration(v, 4); } },
    { key: "az", label: "a.z", group: "Acceleration", unit: "acceleration", fmt: function (v) { return fmtAcceleration(v, 4); } },
    { key: "ngax", label: "a.x", group: "Non-Gravity Acc", unit: "acceleration", fmt: function (v) { return fmtAcceleration(v, 4); } },
    { key: "ngay", label: "a.y", group: "Non-Gravity Acc", unit: "acceleration", fmt: function (v) { return fmtAcceleration(v, 4); } },
    { key: "ngaz", label: "a.z", group: "Non-Gravity Acc", unit: "acceleration", fmt: function (v) { return fmtAcceleration(v, 4); } },
    { key: "a", label: "a", group: "Orbit", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "e", label: "e", group: "Orbit", fmt: function (v) { return fmt(v, 4); } },
    { key: "inc", label: "i", group: "Orbit", unit: "angle", fmt: function (v) { return fmtAngle(v, 4); } },
    { key: "Omega", label: "Ω", group: "Orbit", unit: "angle", fmt: function (v) { return fmtAngle(v, 4); } },
    { key: "omega", label: "ω", group: "Orbit", unit: "angle", fmt: function (v) { return fmtAngle(v, 4); } },
    { key: "f", label: "ν", group: "Orbit", unit: "angle", fmt: function (v) { return fmtAngle(v, 4); } },
    { key: "P", label: "Period", group: "Derived", unit: "time", fmt: function (v) { return fmtTime(v, 3); } },
    { key: "h_orb", label: "h", group: "Derived", unit: "angularMomentum", fmt: function (v) { return fmtAngularMomentum(v, 4); } },
    { key: "d", label: "d", group: "Derived", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "r_peri", label: "r_peri", group: "Apsis", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "r_apo", label: "r_apo", group: "Apsis", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
    { key: "rhill", label: "r_Hill", group: "Apsis", unit: "distance", fmt: function (v) { return fmtDistance(v, 4); } },
  ];

  function renderTables() {
    var panelScrollTop = $tablePanel.scrollTop;
    var panelScrollLeft = $tablePanel.scrollLeft;
    var horizontalScroll = {};
    $tables.querySelectorAll(".body-table-wrap[data-group]").forEach(function (wrap) {
      horizontalScroll[wrap.dataset.group] = wrap.scrollLeft;
    });

    var groups = getBodyGroups();
    var html = "";
    var filter = state.filterText;

    GROUP_ORDER.forEach(function (g) {
      var members = groups[g];
      if (!members || members.length === 0) return;

      // filter
      var filtered = members.filter(function (m) {
        if (!filter) return true;
        return m.id.toLowerCase().indexOf(filter) >= 0;
      });
      if (filtered.length === 0) return;

      var collapsed = state.groupCollapsed[g];
      html += '<div class="group-section">';
      html += '<div class="group-header' + (collapsed ? " collapsed" : "") + '" data-group="' + g + '">';
      html += '<span class="arrow">&#9660;</span>';
      html += '<span style="color:' + GROUP_COLORS[g] + '">' + GROUP_LABELS[g] + '</span>';
      html += '<span class="count">(' + filtered.length + ')</span>';
      html += '</div>';
      html += '<div class="body-table-wrap' + (collapsed ? " hidden" : "") + '" data-group="' + g + '">';
      html += buildTable(filtered);
      html += '</div></div>';
    });

    $tables.innerHTML = html;
    $tablePanel.scrollTop = panelScrollTop;
    $tablePanel.scrollLeft = panelScrollLeft;
    $tables.querySelectorAll(".body-table-wrap[data-group]").forEach(function (wrap) {
      var saved = horizontalScroll[wrap.dataset.group];
      if (saved != null) {
        wrap.scrollLeft = saved;
      }
    });

    // bind group collapse
    $tables.querySelectorAll(".group-header").forEach(function (hdr) {
      hdr.addEventListener("click", function () {
        var g = hdr.dataset.group;
        state.groupCollapsed[g] = !state.groupCollapsed[g];
        hdr.classList.toggle("collapsed");
        hdr.nextElementSibling.classList.toggle("hidden");
      });
    });
  }

  function buildTable(members) {
    var html = '<table class="body-table"><thead><tr>';
    html += '<th class="name-col">Name</th>';
    var lastGroup = "";
    COLS.forEach(function (c) {
      if (c.key === "name") return;
      if (c.group && c.group !== lastGroup) {
        html += '<th class="th-group col-group" colspan="' + countGroupCols(c.group) + '">' + c.group + '</th>';
        lastGroup = c.group;
      }
    });
    html += '</tr><tr><th class="name-col"></th>';
    COLS.forEach(function (c) {
      if (c.key === "name") return;
      var cls = c.group ? "col-group" : "";
      html += '<th class="' + cls + '" data-sort="' + c.key + '">' + columnLabel(c) + '</th>';
    });
    html += '</tr></thead><tbody>';

    members.forEach(function (meta) {
      var s = state.bodyState[meta.idx] || {};
      var o = state.bodyOrbit[meta.idx] || {};
      var rowClasses = ["body-row"];
      if (sameBodyIndex(meta.idx, state.focusBodyIdx)) rowClasses.push("is-focused");
      if (sameBodyIndex(meta.idx, state.referenceBodyIdx)) rowClasses.push("is-reference");
      var group = bodyGroup(meta);
      html += '<tr class="' + rowClasses.join(" ") + '" data-body-idx="' + meta.idx + '">';
      html += '<td class="name-cell" style="color:' + GROUP_COLORS[group] + '">' +
        '<div>' + escapeHtml(meta.id) + statusBadges(meta.idx) + '</div>' + accelSummary(s) + '</td>';
      COLS.forEach(function (c) {
        if (c.key === "name") return;
        var v;
        if (c.key === "h_orb") v = o.h;
        else if (c.key === "r_peri") v = o.r_peri;
        else if (c.key === "r_apo") v = o.r_apo;
        else if (o.hasOwnProperty(c.key)) v = o[c.key];
        else v = s[c.key];
        html += '<td>' + c.fmt(v, meta) + '</td>';
      });
      html += '</tr>';
    });

    html += '</tbody></table>';
    return html;
  }

  function countGroupCols(group) {
    var n = 0;
    COLS.forEach(function (c) { if (c.group === group) n++; });
    return n;
  }

  function accelSummary(s) {
    var unit = unitSuffix("acceleration");
    return '<div class="accel-lines">' +
      '<div>a xyz ' + unit + ': ' + fmtAcceleration(s.ax, 3) + ' / ' + fmtAcceleration(s.ay, 3) + ' / ' + fmtAcceleration(s.az, 3) + '</div>' +
      '<div>nonG xyz ' + unit + ': ' + fmtAcceleration(s.ngax, 3) + ' / ' + fmtAcceleration(s.ngay, 3) + ' / ' + fmtAcceleration(s.ngaz, 3) + '</div>' +
      '</div>';
  }

  function markTableInteraction(ms) {
    tableInteractionUntil = Math.max(tableInteractionUntil, Date.now() + (ms || TABLE_RENDER_DEFER_MS));
  }

  function shouldDeferTableRender() {
    var active = document.activeElement;
    var editingControl = active && (
      active === $trailRange ||
      active === $trailInput ||
      active === $trailSampleRange ||
      active === $trailSampleInput ||
      active === $historyNearAge ||
      active === $historyMidAge ||
      active === $historyMidSample ||
      active === $historyFarSample ||
      active === $futureRange ||
      active === $futureInput ||
      active === $futureSamplesRange ||
      active === $futureSamplesInput ||
      active === $futureRefreshRange ||
      active === $futureRefreshInput ||
      active === $distanceUnit ||
      active === $timeUnit ||
      active === $sceneDistanceUnit
    );
    return Date.now() < tableInteractionUntil || Boolean(editingControl);
  }

  function requestTableRender(immediate) {
    if (tableRenderTimer != null) {
      clearTimeout(tableRenderTimer);
      tableRenderTimer = null;
    }
    if (immediate || !shouldDeferTableRender()) {
      renderTables();
      return;
    }
    tableRenderTimer = setTimeout(function () {
      tableRenderTimer = null;
      requestTableRender(false);
    }, TABLE_RENDER_DEFER_MS);
  }

  function statusBadges(idx) {
    var html = "";
    if (sameBodyIndex(idx, state.referenceBodyIdx)) html += '<span class="row-badge">REF</span>';
    if (sameBodyIndex(idx, state.focusBodyIdx)) html += '<span class="row-badge">FOCUS</span>';
    return html;
  }

  // ---- 3D orbit view ----
  function clamp(v, min, max) {
    return Math.max(min, Math.min(max, v));
  }

  function setOrbitPreset(proj) {
    if (proj === "xz") {
      orbitCamera.yaw = 0;
      orbitCamera.pitch = Math.PI / 2;
    } else if (proj === "yz") {
      orbitCamera.yaw = -Math.PI / 2;
      orbitCamera.pitch = Math.PI / 2;
    } else {
      orbitCamera.yaw = 0;
      orbitCamera.pitch = 0;
    }
  }

  function resizeOrbitCanvas() {
    var rect = orbitCanvas.getBoundingClientRect();
    var dpr = window.devicePixelRatio || 1;
    var w = Math.max(1, Math.floor(rect.width * dpr));
    var h = Math.max(1, Math.floor(rect.height * dpr));
    if (orbitCanvas.width !== w || orbitCanvas.height !== h) {
      orbitCanvas.width = w;
      orbitCanvas.height = h;
    }
    orbitCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { width: rect.width, height: rect.height };
  }

  function rotatePoint(p) {
    var cy = Math.cos(orbitCamera.yaw);
    var sy = Math.sin(orbitCamera.yaw);
    var cp = Math.cos(orbitCamera.pitch);
    var sp = Math.sin(orbitCamera.pitch);
    var x1 = cy * p.x - sy * p.y;
    var y1 = sy * p.x + cy * p.y;
    var z1 = p.z;
    return {
      x: x1,
      y: cp * y1 - sp * z1,
      z: sp * y1 + cp * z1,
    };
  }

  function projectPoint(p, cx, cy, scale) {
    var r = rotatePoint(p);
    return {
      x: cx + r.x * scale,
      y: cy - r.y * scale,
      z: r.z,
    };
  }

  function subtractPoint(a, b) {
    return {
      x: (a && a.x || 0) - (b && b.x || 0),
      y: (a && a.y || 0) - (b && b.y || 0),
      z: (a && a.z || 0) - (b && b.z || 0),
    };
  }

  function currentBodyPoint(idx) {
    var body = state.bodyState[idx];
    return body ? point3D(body) : null;
  }

  function distanceBetweenBodies(aIdx, bIdx) {
    var a = currentBodyPoint(aIdx);
    var b = currentBodyPoint(bIdx);
    if (!a || !b) return null;
    var dx = a.x - b.x;
    var dy = a.y - b.y;
    var dz = a.z - b.z;
    return Math.sqrt(dx * dx + dy * dy + dz * dz);
  }

  function fitOrbitToBody(idx) {
    if (state.referenceBodyIdx != null && state.referenceBodyIdx !== idx) {
      var refDistance = distanceBetweenBodies(idx, state.referenceBodyIdx);
      if (refDistance != null && refDistance > 0) {
        state.viewExtentOverride = refDistance * 1.35;
        orbitCamera.zoom = 100;
        return;
      }
    }
    var best = null;
    state.bodies.forEach(function (meta) {
      if (meta.idx === idx) return;
      var d = distanceBetweenBodies(idx, meta.idx);
      if (d == null || d <= 0) return;
      if (best == null || d < best) best = d;
    });
    if (best != null) {
      state.viewExtentOverride = best * 2.5;
      orbitCamera.zoom = 120;
    }
  }

  function currentReferencePoint() {
    if (state.referenceBodyIdx == null) return null;
    return currentBodyPoint(state.referenceBodyIdx);
  }

  function referencePointForTrail(trail, i) {
    if (state.referenceBodyIdx == null) return null;
    var refTrail = state.trails[state.referenceBodyIdx] || [];
    var point = trail && trail[i];
    if (point && point.t != null) {
      for (var j = refTrail.length - 1; j >= 0; j--) {
        if (refTrail[j].t === point.t) return refTrail[j];
      }
    }
    var alignedIndex = refTrail.length - (trail ? trail.length : 0) + i;
    if (alignedIndex >= 0 && alignedIndex < refTrail.length) return refTrail[alignedIndex];
    return currentReferencePoint();
  }

  function toReferencePoint(p, trail, i) {
    var ref = trail ? referencePointForTrail(trail, i) : currentReferencePoint();
    return subtractPoint(p, ref);
  }

  function focusCenterPoint() {
    if (state.focusBodyIdx == null) return { x: 0, y: 0, z: 0 };
    var focus = currentBodyPoint(state.focusBodyIdx);
    if (!focus) return { x: 0, y: 0, z: 0 };
    return subtractPoint(focus, currentReferencePoint());
  }

  function toViewPoint(p, trail, i) {
    return subtractPoint(toReferencePoint(p, trail, i), focusCenterPoint());
  }

  function sameFutureTime(a, b) {
    if (a == null || b == null) return false;
    var scale = Math.max(1, Math.abs(a), Math.abs(b));
    return Math.abs(a - b) <= scale * 1.0e-9;
  }

  function futureTrailForBody(idx) {
    var direct = state.futureTrails[idx];
    var meta = bodyMetaByIdx(idx);
    if (direct && direct.points && (!meta || !direct.id || sameBodyId(direct.id, meta.id))) {
      return direct;
    }
    if (!meta) return direct || null;
    var targetId = normalizeBodyId(meta.id);
    var keys = Object.keys(state.futureTrails);
    for (var i = 0; i < keys.length; i++) {
      var trail = state.futureTrails[keys[i]];
      if (trail && trail.points && normalizeBodyId(trail.id) === targetId) {
        return trail;
      }
    }
    return direct || null;
  }

  function futurePointForBodyAt(idx, time) {
    var trail = futureTrailForBody(idx);
    if (!trail || !trail.points || time == null) return null;
    var points = trail.points;
    var lo = 0;
    var hi = points.length - 1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      var mt = points[mid].t;
      if (sameFutureTime(mt, time)) return points[mid];
      if (mt < time) lo = mid + 1;
      else hi = mid - 1;
    }
    if (lo < points.length && sameFutureTime(points[lo].t, time)) return points[lo];
    if (hi >= 0 && sameFutureTime(points[hi].t, time)) return points[hi];
    return null;
  }

  function referencePointForFuture(point) {
    if (state.referenceBodyIdx == null) return null;
    return futurePointForBodyAt(state.referenceBodyIdx, point.t) || currentReferencePoint();
  }

  function toFutureViewPoint(p) {
    return subtractPoint(subtractPoint(p, referencePointForFuture(p)), focusCenterPoint());
  }

  function referenceCoordToViewPoint(p) {
    return subtractPoint(p, focusCenterPoint());
  }

  function projectReferencePoint(p, cx, cy, scale) {
    return projectPoint(referenceCoordToViewPoint(p), cx, cy, scale);
  }

  function bodyGroup(meta) {
    var s = state.bodyState[meta.idx] || {};
    var m = s.m != null ? s.m : (meta.m || 0);
    return meta.group || classifyBody(m, meta.tags) || "unknown";
  }

  function futureLowerBound(points, time) {
    var lo = 0;
    var hi = points.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if ((points[mid].t == null ? -Infinity : points[mid].t) < time) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  function futureUpperBound(points, time) {
    var lo = 0;
    var hi = points.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if ((points[mid].t == null ? Infinity : points[mid].t) <= time) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  function sampleFutureWindow(points, first, last, maxPoints) {
    var count = last - first + 1;
    if (count <= 0) return [];
    var stride = Math.max(1, Math.ceil(count / Math.max(2, maxPoints || count)));
    var out = [];
    for (var i = first; i <= last; i += stride) out.push(points[i]);
    if (out[out.length - 1] !== points[last]) out.push(points[last]);
    return out;
  }

  function visibleFuturePoints(trail, maxPoints) {
    if (!trail || !trail.points || state.futureHorizon <= 0) return [];
    var points = trail.points;
    if (points.length === 0) return [];
    if (points[0].t == null) return sampleFutureWindow(points, 0, points.length - 1, maxPoints);
    var start = Number(state.simTime) || 0;
    var end = start + state.futureHorizon;
    var first = futureLowerBound(points, start - 1.0e-9);
    var last = futureUpperBound(points, end + 1.0e-9) - 1;
    if (last - first + 1 < 2 && points.length >= 2) {
      var anchor = clamp(first, 1, points.length - 1);
      first = anchor - 1;
      last = anchor;
    }
    return sampleFutureWindow(points, first, last, maxPoints);
  }

  function visibleFuturePointsForBody(idx, maxPoints) {
    var trail = futureTrailForBody(idx);
    var points = visibleFuturePoints(trail, maxPoints);
    if (points.length === 0) return points;
    var current = currentBodyPoint(idx);
    if (!current) return points;
    var currentTime = Number(state.simTime) || 0;
    var tolerance = Math.max(1, Math.abs(currentTime)) * 1.0e-9;
    var anchor = { t: currentTime, x: current.x, y: current.y, z: current.z };
    var futureOnly = points.filter(function (p) {
      return p.t == null || p.t > currentTime + tolerance;
    });
    return [anchor].concat(futureOnly);
  }

  function futureDrawBudgetPerBody() {
    var futureBodyCount = Math.max(1, Object.keys(state.futureTrails).length || state.bodies.length || 1);
    return clamp(Math.floor(FUTURE_DRAW_TOTAL_POINTS_MAX / futureBodyCount), 8, FUTURE_DRAW_POINTS_MAX);
  }

  function getOrbitExtent() {
    if (state.viewExtentOverride != null && state.viewExtentOverride > 0) {
      return state.viewExtentOverride;
    }
    var extent = 1;
    state.bodies.forEach(function (meta) {
      var trail = state.trails[meta.idx] || [];
      trail.forEach(function (p, i) {
        var viewPoint = toViewPoint(p, trail, i);
        extent = Math.max(extent, Math.abs(viewPoint.x), Math.abs(viewPoint.y), Math.abs(viewPoint.z));
      });
      visibleFuturePointsForBody(meta.idx, FUTURE_EXTENT_POINTS_PER_BODY).forEach(function (p) {
        var futurePoint = toFutureViewPoint(p);
        extent = Math.max(extent, Math.abs(futurePoint.x), Math.abs(futurePoint.y), Math.abs(futurePoint.z));
      });
      var current = state.bodyState[meta.idx];
      if (current) {
        var currentViewPoint = toViewPoint(point3D(current));
        extent = Math.max(extent, Math.abs(currentViewPoint.x), Math.abs(currentViewPoint.y), Math.abs(currentViewPoint.z));
      }
    });
    return extent;
  }

  function orbitZoomFactor() {
    return Math.max(orbitCamera.zoom / 100, 1.0e-12);
  }

  function getViewportWorldExtent(width, height, scale) {
    if (!isFinite(scale) || scale <= 0) return 1;
    return Math.max(1, (Math.max(width, height) * 0.58) / scale);
  }

  function niceGridStep(rawStep) {
    if (!isFinite(rawStep) || rawStep <= 0) return 1;
    var power = Math.pow(10, Math.floor(Math.log10(rawStep)));
    var base = rawStep / power;
    if (base <= 1) return power;
    if (base <= 2) return 2 * power;
    if (base <= 5) return 5 * power;
    return 10 * power;
  }

  function drawOrbitGrid(cx, cy, scale, extent) {
    var gridExtent = Math.max(1, extent || 1);
    var center = focusCenterPoint();
    var step = niceGridStep(ORBIT_GRID_TARGET_PX / Math.max(scale, 1.0e-30));
    var x0 = Math.floor((center.x - gridExtent) / step);
    var x1 = Math.ceil((center.x + gridExtent) / step);
    var y0 = Math.floor((center.y - gridExtent) / step);
    var y1 = Math.ceil((center.y + gridExtent) / step);
    var lineExtent = Math.ceil(gridExtent / step) * step;

    orbitCtx.lineWidth = 1;
    orbitCtx.strokeStyle = "rgba(139, 148, 158, 0.16)";
    for (var yi = y0; yi <= y1; yi++) {
      var y = yi * step;
      drawReferenceLine({ x: center.x - lineExtent, y: y, z: center.z }, { x: center.x + lineExtent, y: y, z: center.z }, cx, cy, scale);
    }
    for (var xi = x0; xi <= x1; xi++) {
      var x = xi * step;
      drawReferenceLine({ x: x, y: center.y - lineExtent, z: center.z }, { x: x, y: center.y + lineExtent, z: center.z }, cx, cy, scale);
    }

    drawAxis("X", "#f85149", { x: center.x - lineExtent, y: center.y, z: center.z }, { x: center.x + lineExtent, y: center.y, z: center.z }, cx, cy, scale);
    drawAxis("Y", "#3fb950", { x: center.x, y: center.y - lineExtent, z: center.z }, { x: center.x, y: center.y + lineExtent, z: center.z }, cx, cy, scale);
    drawAxis("Z", "#58a6ff", { x: center.x, y: center.y, z: center.z - lineExtent }, { x: center.x, y: center.y, z: center.z + lineExtent }, cx, cy, scale);
  }

  function drawReferenceLine(a, b, cx, cy, scale) {
    var pa = projectReferencePoint(a, cx, cy, scale);
    var pb = projectReferencePoint(b, cx, cy, scale);
    orbitCtx.beginPath();
    orbitCtx.moveTo(pa.x, pa.y);
    orbitCtx.lineTo(pb.x, pb.y);
    orbitCtx.stroke();
  }

  function drawAxis(label, color, a, b, cx, cy, scale) {
    orbitCtx.strokeStyle = color;
    orbitCtx.fillStyle = color;
    orbitCtx.globalAlpha = 0.74;
    drawReferenceLine(a, b, cx, cy, scale);
    var p = projectReferencePoint(b, cx, cy, scale);
    orbitCtx.font = "11px Cascadia Code, monospace";
    orbitCtx.fillText(label, p.x + 5, p.y - 5);
    orbitCtx.globalAlpha = 1;
  }

  function drawProjectedPath(projected) {
    if (projected.length < 2) return;
    orbitCtx.beginPath();
    orbitCtx.moveTo(projected[0].x, projected[0].y);
    if (!state.futureSmooth || projected.length < 3) {
      for (var i = 1; i < projected.length; i++) {
        orbitCtx.lineTo(projected[i].x, projected[i].y);
      }
      orbitCtx.stroke();
      return;
    }
    for (var j = 1; j < projected.length - 1; j++) {
      var midX = (projected[j].x + projected[j + 1].x) * 0.5;
      var midY = (projected[j].y + projected[j + 1].y) * 0.5;
      orbitCtx.quadraticCurveTo(projected[j].x, projected[j].y, midX, midY);
    }
    var last = projected[projected.length - 1];
    orbitCtx.lineTo(last.x, last.y);
    orbitCtx.stroke();
  }

  function drawFutureTrails(cx, cy, scale) {
    if (state.futureHorizon <= 0) return;
    orbitCtx.save();
    orbitCtx.setLineDash([7, 5]);
    var budget = futureDrawBudgetPerBody();
    state.bodies.forEach(function (meta) {
      var drawMax = clamp(Math.min(state.futureSamples, budget), 2, FUTURE_DRAW_POINTS_MAX);
      var points = visibleFuturePointsForBody(meta.idx, drawMax);
      if (points.length < 2) return;
      var g = bodyGroup(meta);
      var color = GROUP_COLORS[g] || "#8b949e";
      orbitCtx.strokeStyle = color;
      orbitCtx.globalAlpha = 0.78;
      orbitCtx.lineWidth = 1.25;
      var projected = points.map(function (p) {
        return projectPoint(toFutureViewPoint(p), cx, cy, scale);
      });
      drawProjectedPath(projected);
    });
    orbitCtx.restore();
  }

  function updateOrbitChart() {
    var size = resizeOrbitCanvas();
    var width = size.width;
    var height = size.height;
    orbitCtx.clearRect(0, 0, width, height);
    orbitCtx.fillStyle = "#0d1117";
    orbitCtx.fillRect(0, 0, width, height);

    var cx = width / 2;
    var cy = height / 2;
    var extent = getOrbitExtent();
    var scale = (Math.min(width, height) * 0.42 / extent) * orbitZoomFactor();
    var viewportExtent = getViewportWorldExtent(width, height, scale);

    drawOrbitGrid(cx, cy, scale, viewportExtent);

    var points = [];
    state.bodies.forEach(function (meta) {
      var trail = state.trails[meta.idx] || [];
      if (trail.length === 0) return;
      var g = bodyGroup(meta);
      var color = GROUP_COLORS[g] || "#8b949e";
      orbitCtx.strokeStyle = color;
      orbitCtx.globalAlpha = 0.46;
      orbitCtx.lineWidth = 1;
      orbitCtx.beginPath();
      trail.forEach(function (p, i) {
        var pp = projectPoint(toViewPoint(p, trail, i), cx, cy, scale);
        if (i === 0) orbitCtx.moveTo(pp.x, pp.y);
        else orbitCtx.lineTo(pp.x, pp.y);
      });
      orbitCtx.stroke();
      orbitCtx.globalAlpha = 1;

      var current = state.bodyState[meta.idx] ? point3D(state.bodyState[meta.idx]) : trail[trail.length - 1];
      var projected = projectPoint(toViewPoint(current), cx, cy, scale);
      points.push({
        x: projected.x,
        y: projected.y,
        z: projected.z,
        color: color,
        radius: currentRadius(state.bodyState[meta.idx] || meta),
      });
    });

    drawFutureTrails(cx, cy, scale);

    points.sort(function (a, b) { return a.z - b.z; });
    points.forEach(function (p) {
      orbitCtx.beginPath();
      orbitCtx.fillStyle = p.color;
      orbitCtx.strokeStyle = "rgba(230, 237, 243, 0.7)";
      orbitCtx.lineWidth = 1;
      orbitCtx.arc(p.x, p.y, p.radius, 0, Math.PI * 2);
      orbitCtx.fill();
      orbitCtx.stroke();
    });

    drawOrbitHud(width, height, extent, viewportExtent);
  }

  function currentRadius(body) {
    var mass = body && body.m != null ? Math.abs(body.m) : 0;
    if (mass <= 0) return 3;
    return clamp(2.5 + Math.log10(mass + 1) * 0.18, 3, 7);
  }

  function drawTrimmedText(text, x, y, maxWidth) {
    if (orbitCtx.measureText(text).width <= maxWidth) {
      orbitCtx.fillText(text, x, y);
      return;
    }
    var trimmed = text;
    while (trimmed.length > 3 && orbitCtx.measureText(trimmed + "...").width > maxWidth) {
      trimmed = trimmed.slice(0, -1);
    }
    orbitCtx.fillText(trimmed + "...", x, y);
  }

  function drawOrbitHud(width, height, fitExtent, viewportExtent) {
    orbitCtx.fillStyle = "rgba(139, 148, 158, 0.86)";
    orbitCtx.font = "11px Cascadia Code, monospace";
    var ref = state.referenceBodyIdx == null ? "inertial" : bodyName(state.referenceBodyIdx);
    var focus = state.focusBodyIdx == null ? "none" : bodyName(state.focusBodyIdx);
    var timeUnit = selectedTimeUnit();
    var distanceUnit = selectedDistanceUnit();
    var future = fmt(rawTimeToDisplay(state.futureHorizon), 3);
    if (state.futureAvailableHorizon > 0) future += "/" + fmt(rawTimeToDisplay(state.futureAvailableHorizon), 3);
    future += " " + timeUnit;
    future += "  |  samples " + state.futureSamples;
    if (state.futureDt > 0) future += " @ " + fmt(rawTimeToDisplay(state.futureDt), 3) + " " + timeUnit;
    var line =
      "ref " + ref +
      "  |  focus " + focus +
      "  |  future " + future +
      "  |  fit " + fmt(rawDistanceToDisplay(fitExtent), 3) + " " + distanceUnit +
      "  |  view " + fmt(rawDistanceToDisplay(viewportExtent), 3) + " " + distanceUnit +
      "  |  zoom " + fmt(orbitZoomFactor(), 3) + "x";
    drawTrimmedText(line, 10, height - 12, Math.max(40, width - 20));
  }

  // ---- Energy chart ----
  function updateEnergyChart() {
    energyChart.data.datasets[0].data = state.energyHistory.map(function (e) {
      return { x: rawTimeToDisplay(e.t), y: e.energy };
    });
    energyChart.update("none");
  }

  // ---- Events ----
  function renderEvents() {
    var html = "";
    state.events.slice(-50).forEach(function (evt) {
      var label = "t=" + fmt(evt.t, 3);
      var detail = "collision: body " + evt.p1 + " -> body " + evt.p2;
      if (evt.type === "command_ack") {
        label = "cmd";
        detail = (evt.ok ? "ok: " : "failed: ") + (evt.command || "command");
        if (evt.error) detail += " | " + evt.error;
      }
      html += '<div class="evt"><span class="t">' + escapeHtml(label) + '</span> <span class="detail">' + escapeHtml(detail) + '</span></div>';
    });
    $eventLog.innerHTML = html;
    $eventLog.scrollTop = $eventLog.scrollHeight;
  }

  // ---- Init ----
  connect();
})();
