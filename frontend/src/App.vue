<template>
  <header>
    <h1>CDE2 Dashboard</h1>
    <div id="status-bar">
      <span class="status" :class="wsStatus">{{ wsStatus }}</span>
      <span>{{ simTimeLabel }}</span>
      <span>{{ bodyInfoLabel }}</span>
      <label class="unit-control">
        <span>Dist</span>
        <select :value="distanceUnit" @change="changeDistanceUnit($event.target.value)">
          <option v-for="unit in distanceUnits" :key="unit" :value="unit">{{ unit }}</option>
        </select>
      </label>
      <label class="unit-control">
        <span>Time</span>
        <select :value="timeUnit" @change="changeTimeUnit($event.target.value)">
          <option v-for="unit in timeUnits" :key="unit" :value="unit">{{ unit }}</option>
        </select>
      </label>
      <label class="unit-control">
        <span>Raw</span>
        <select v-model="sceneDistanceUnit" disabled>
          <option v-for="unit in distanceUnits" :key="unit" :value="unit">{{ unit }}</option>
        </select>
      </label>
      <label class="unit-control runtime-control">
        <span>Speed</span>
        <input
          v-model.number="runtimeTimingDraft.timeScale"
          type="number"
          min="0"
          step="any"
          @focus="runtimeTimingEditing.timeScale = true"
          @blur="runtimeTimingEditing.timeScale = false"
          @keydown.enter="sendRuntimeTimingCommand"
        >
      </label>
      <label class="unit-control runtime-control">
        <span>FPS</span>
        <input
          v-model.number="runtimeTimingDraft.outputFps"
          type="number"
          min="0.001"
          step="any"
          @focus="runtimeTimingEditing.outputFps = true"
          @blur="runtimeTimingEditing.outputFps = false"
          @keydown.enter="sendRuntimeTimingCommand"
        >
      </label>
      <button class="runtime-action" type="button" :class="{ active: runtimePaused }" @click="toggleRuntimePaused">{{ runtimePaused ? "Resume" : "Pause" }}</button>
      <button class="runtime-action" type="button" @click="sendRuntimeTimingCommand">Apply</button>
      <span class="runtime-status">{{ runtimeTimingLabel }}</span>
      <div class="runtime-step-group">
        <button class="runtime-action" type="button" @click="sendRuntimeStep(1)">+1s</button>
        <button class="runtime-action" type="button" @click="sendRuntimeStep(60)">+1m</button>
        <button class="runtime-action" type="button" @click="sendRuntimeStep(3600)">+1h</button>
        <button class="runtime-action" type="button" @click="sendRuntimeStep(86400)">+1d</button>
      </div>
      <label class="unit-control runtime-control runtime-jump">
        <span>Jump</span>
        <input
          v-model.trim="runtimeSeekInput"
          type="text"
          placeholder="1h / t=3600 / UTCG"
          @keydown.enter="sendRuntimeJump"
        >
      </label>
      <button class="runtime-action" type="button" @click="sendRuntimeJump">Go</button>
      <span v-if="runtimeSeekPreviewLabel" class="runtime-status runtime-preview-status" :class="{ error: runtimeSeekPreview.error }">{{ runtimeSeekPreviewLabel }}</span>
      <input id="search" v-model.trim="filterText" type="text" placeholder="Filter bodies...">
    </div>
  </header>

  <main>
    <section ref="layoutGrid" class="dashboard-grid" @scroll="hideBodyMenu">
      <div class="grid-stack-item" gs-id="trajectory" gs-x="0" gs-y="0" gs-w="7" gs-h="3" gs-min-w="4" gs-min-h="2">
        <section class="grid-stack-item-content panel trajectory-panel">
        <div class="chart-header">
          <span>Trajectories</span>
          <span class="muted">{{ totalHistoryPoints }} pts</span>
        </div>
        <div class="trajectory-grid">
          <div class="section-title">Future</div>
          <label class="wide-control">
            <span>Future</span>
            <input v-model.number="trajectoryDraft.futureHorizon" type="range" min="0" :max="displayFutureMax" :step="displayMinuteStep">
            <input v-model.number="trajectoryDraft.futureHorizon" type="number" min="0" :max="displayFutureMax" :step="displayMinuteStep">
          </label>
          <label class="wide-control">
            <span>Samples</span>
            <input v-model.number="trajectoryDraft.futureSamples" type="range" min="16" max="2048" step="1">
            <input v-model.number="trajectoryDraft.futureSamples" type="number" min="16" max="8192" step="1">
          </label>
          <label>
            <span>Future mode</span>
            <select v-model="trajectoryDraft.futureSamplingMode" :disabled="!trajectoryPeriodControlsEnabled">
              <option value="manual">Manual</option>
              <option value="period">Period</option>
            </select>
          </label>
          <label v-if="trajectoryDraft.futureSamplingMode === 'period'">
            <span>Cycles</span>
            <input v-model.number="trajectoryDraft.futurePeriodCycles" type="number" min="0.01" step="0.25" :disabled="!trajectoryPeriodControlsEnabled">
          </label>
          <label v-if="trajectoryDraft.futureSamplingMode === 'period'">
            <span>Pts/cycle</span>
            <input v-model.number="trajectoryDraft.futurePeriodPoints" type="number" min="1" max="8192" step="1" :disabled="!trajectoryPeriodControlsEnabled">
          </label>
          <div v-if="trajectoryDraft.futureSamplingMode === 'period'" class="period-preview">{{ futurePeriodPreview }}</div>
          <label class="wide-control">
            <span>Refresh</span>
            <input v-model.number="trajectoryDraft.futureRefresh" type="range" :min="displayRefreshMin" :max="displayFutureMax" :step="displayRefreshMin">
            <input v-model.number="trajectoryDraft.futureRefresh" type="number" :min="displayRefreshMin" :max="displayFutureMax" :step="displayRefreshMin">
          </label>
          <label class="inline-toggle">
            <input v-model="trajectoryDraft.futureSmooth" type="checkbox">
            <span>Smooth</span>
          </label>

          <div class="section-title">History</div>
          <label class="wide-control">
            <span>Trail</span>
            <input v-model.number="trajectoryDraft.maxTrail" type="range" min="1" max="20000" step="1">
            <input v-model.number="trajectoryDraft.maxTrail" type="number" min="1" max="20000" step="1">
          </label>
          <label class="wide-control">
            <span>Trail dt</span>
            <input v-model.number="trajectoryDraft.trailSampleInterval" type="range" min="0" :max="displayFutureMax" :step="displaySecondStep">
            <input v-model.number="trajectoryDraft.trailSampleInterval" type="number" min="0" :max="displayFutureMax" :step="displaySecondStep">
          </label>
          <label>
            <span>History mode</span>
            <select v-model="trajectoryDraft.historySamplingMode" :disabled="!trajectoryPeriodControlsEnabled">
              <option value="manual">Manual</option>
              <option value="period">Period</option>
            </select>
          </label>
          <label v-if="trajectoryDraft.historySamplingMode === 'period'">
            <span>Pts/cycle</span>
            <input v-model.number="trajectoryDraft.historyPeriodPoints" type="number" min="1" max="20000" step="1" :disabled="!trajectoryPeriodControlsEnabled">
          </label>
          <div v-if="trajectoryDraft.historySamplingMode === 'period'" class="period-preview">{{ historyPeriodPreview }}</div>
          <label><span>Near</span><input v-model.number="trajectoryDraft.historyNearAge" type="number" min="0" step="any"></label>
          <label><span>Mid</span><input v-model.number="trajectoryDraft.historyMidAge" type="number" min="0" step="any"></label>
          <label><span>Mid dt</span><input v-model.number="trajectoryDraft.historyMidInterval" type="number" min="0" step="any"></label>
          <label><span>Far dt</span><input v-model.number="trajectoryDraft.historyFarInterval" type="number" min="0" step="any"></label>
          <label><span>Table Hz</span><input v-model.number="trajectoryDraft.tableRefreshHz" type="number" min="0.2" max="60" step="0.1"></label>
          <label class="inline-toggle">
            <input v-model="trajectoryDraft.historyCompactEnabled" type="checkbox">
            <span>Auto</span>
          </label>
          <div class="trajectory-actions">
            <button class="tool-button" type="button" @click="selectAllTrajectoryBodies">All</button>
            <button class="tool-button" type="button" @click="clearTrajectorySelection">Clear</button>
            <button class="tool-button" type="button" :disabled="trajectorySelectedCount !== 1" @click="loadTrajectoryDraftFromSelected">Load</button>
            <button class="tool-button" type="button" :disabled="trajectorySelectedCount < 1" @click="resetSelectedTrajectoryOverrides">Reset</button>
            <button class="tool-button primary" type="button" @click="applyTrajectoryDraft">Apply {{ trajectorySelectedCount ? `(${trajectorySelectedCount})` : 'Default' }}</button>
          </div>
          <button class="tool-button" type="button" @click="compactHistoryNow(true)">Compact</button>
          <button class="tool-button" type="button" @click="clearHistoryTrails">Clear</button>
        </div>
        </section>
      </div>

      <div class="grid-stack-item" gs-id="bodies" gs-x="0" gs-y="3" gs-w="7" gs-h="7" gs-min-w="4" gs-min-h="4">
        <section id="body-tables" class="grid-stack-item-content panel table-panel" ref="tablePanel" @scroll="hideBodyMenu">
        <div v-for="group in visibleGroups" :key="group.key" class="group-section">
          <div class="group-header" :class="{ collapsed: state.groupCollapsed[group.key] }" @click="toggleGroup(group.key)">
            <span class="arrow">&#9660;</span>
            <span :style="{ color: group.color }">{{ group.label }}</span>
            <span class="count">({{ group.members.length }})</span>
          </div>
          <div class="body-table-wrap" :class="{ hidden: state.groupCollapsed[group.key] }">
            <table class="body-table">
              <thead>
                <tr>
                  <th class="name-col">Name</th>
                  <th v-for="header in headerGroups" :key="header.key" class="th-group col-group" :colspan="header.count">{{ header.label }}</th>
                </tr>
                <tr>
                  <th class="name-col"></th>
                  <th v-for="col in dataColumns" :key="col.key" class="col-group" @click="setSort(col.key)">{{ columnLabel(col) }}</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="meta in group.members"
                  :key="meta.idx"
                  class="body-row"
                  :class="{ 'is-focused': sameBodyIndex(meta.idx, state.focusBodyIdx), 'is-reference': sameBodyIndex(meta.idx, state.referenceBodyIdx) }"
                  @contextmenu.prevent="showBodyMenu($event, meta.idx)"
                >
                  <td class="name-cell" :style="{ color: groupColor(bodyGroup(meta)) }">
                    <div class="name-line">
                      <input class="traj-check" type="checkbox" :checked="isTrajectorySelected(meta.idx)" @click.stop @change="toggleTrajectorySelection(meta.idx, $event.target.checked)">
                      <span>{{ meta.id }}</span>
                      <span v-if="hasTrajectoryOverride(meta.idx)" class="row-badge">TRJ</span>
                      <span class="row-badge">{{ visualLabel(meta) }}</span>
                      <span v-if="displayFrameBadge(meta.idx)" class="row-badge" :title="displayFrameTitle(meta.idx)">{{ displayFrameBadge(meta.idx) }}</span>
                      <span v-if="sameBodyIndex(meta.idx, state.referenceBodyIdx)" class="row-badge">REF</span><span v-if="sameBodyIndex(meta.idx, state.focusBodyIdx)" class="row-badge">FOCUS</span>
                    </div>
                    <div class="accel-lines">
                      <div>a xyz {{ unitSuffix('acceleration') }}: {{ fmtAcceleration(tableBodyState(meta.idx).ax, 3) }} / {{ fmtAcceleration(tableBodyState(meta.idx).ay, 3) }} / {{ fmtAcceleration(tableBodyState(meta.idx).az, 3) }}</div>
                      <div>nonG xyz {{ unitSuffix('acceleration') }}: {{ fmtAcceleration(tableBodyState(meta.idx).ngax, 3) }} / {{ fmtAcceleration(tableBodyState(meta.idx).ngay, 3) }} / {{ fmtAcceleration(tableBodyState(meta.idx).ngaz, 3) }}</div>
                    </div>
                  </td>
                  <td v-for="col in dataColumns" :key="col.key">{{ formatColumn(col, meta) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        </section>
      </div>

      <div class="grid-stack-item" gs-id="orbit" gs-x="7" gs-y="0" gs-w="5" gs-h="5" gs-min-w="4" gs-min-h="4">
        <section class="grid-stack-item-content panel orbit-panel">
        <div class="chart-header">
          <span>Orbit View</span>
          <div class="orbit-controls">
            <button class="orbit-action" type="button" title="Reset tile layout" @click="resetPanelLayout">Layout</button>
            <button class="orbit-action" type="button" title="Fit all bodies" @click="fitAll">All</button>
            <button class="orbit-action" type="button" title="Open viewer window" @click="openPopout">Popout</button>
            <div class="proj-toggle">
              <button :class="{ active: state.projection === 'xy' }" @click="setProjection('xy')">XY</button>
              <button :class="{ active: state.projection === 'xz' }" @click="setProjection('xz')">XZ</button>
              <button :class="{ active: state.projection === 'yz' }" @click="setProjection('yz')">YZ</button>
            </div>
          </div>
        </div>
        <ThreeOrbitView
          ref="orbitView"
          :viewer-frame="viewerFrame"
          :future-horizon="state.futureHorizon"
          :future-samples="state.futureSamples"
          :future-available-horizon="state.futureAvailableHorizon"
          :future-dt="state.futureDt"
          :scene-version="sceneVersion"
          :colors="groupColors"
          :distance-unit="distanceUnit"
          :time-unit="timeUnit"
          :raw-distance-to-display="rawDistanceToDisplay"
          :raw-time-to-display="rawTimeToDisplay"
          :fmt="fmt"
          :camera-state="cameraState"
          @camera-change="handleViewerCameraChange"
        />
        </section>
      </div>

      <div class="grid-stack-item" gs-id="energy" gs-x="0" gs-y="10" gs-w="7" gs-h="3" gs-min-w="3" gs-min-h="2">
        <section class="grid-stack-item-content panel energy-panel">
        <div class="chart-header"><span>Energy Drift</span></div>
        <canvas ref="energyCanvas"></canvas>
        </section>
      </div>

      <div class="grid-stack-item" gs-id="spawn" gs-x="7" gs-y="5" gs-w="5" gs-h="5" gs-min-w="4" gs-min-h="4">
        <section class="grid-stack-item-content panel spawn-panel" :data-mode="spawn.mode">
        <div class="chart-header"><span>Create Body</span></div>
        <div class="spawn-grid">
          <label><span>ID</span><input v-model.trim="spawn.id" type="text"></label>
          <label><span>Kind</span><select v-model="spawn.group"><option value="probe">probe</option><option value="ship">ship</option><option value="debris">debris</option></select></label>
          <label><span>Mode</span><select v-model="spawn.mode"><option value="orbit">elements</option><option value="state">state</option></select></label>
          <label><span>Frame</span><select v-model="spawn.frame"><option value="reference">reference</option><option value="focus">focus</option><option value="primary">primary</option><option value="inertial">inertial</option></select></label>
          <label><span>Radius</span><input v-model.number="spawn.radius" type="number" step="any"></label>
          <label class="spawn-orbit"><span>a</span><input v-model.number="spawn.a" type="number" step="any"></label>
          <label class="spawn-orbit"><span>e</span><input v-model.number="spawn.e" type="number" step="any" min="0" max="0.999999"></label>
          <label class="spawn-orbit"><span>i deg</span><input v-model.number="spawn.inc" type="number" step="any"></label>
          <label class="spawn-orbit"><span>RAAN deg</span><input v-model.number="spawn.raan" type="number" step="any"></label>
          <label class="spawn-orbit"><span>argp deg</span><input v-model.number="spawn.argp" type="number" step="any"></label>
          <label class="spawn-orbit"><span>phi deg</span><input v-model.number="spawn.phi" type="number" step="any"></label>
          <label class="spawn-orbit"><span>T</span><input v-model.number="spawn.time" type="number" step="any"></label>
          <label class="spawn-state"><span>x</span><input v-model.number="spawn.x" type="number" step="any"></label>
          <label class="spawn-state"><span>y</span><input v-model.number="spawn.y" type="number" step="any"></label>
          <label class="spawn-state"><span>z</span><input v-model.number="spawn.z" type="number" step="any"></label>
          <label class="spawn-state"><span>vx</span><input v-model.number="spawn.vx" type="number" step="any"></label>
          <label class="spawn-state"><span>vy</span><input v-model.number="spawn.vy" type="number" step="any"></label>
          <label class="spawn-state"><span>vz</span><input v-model.number="spawn.vz" type="number" step="any"></label>
          <label class="spawn-visual"><span>Visual</span><select v-model="spawn.visual.geometry"><option v-for="item in visualGeometries" :key="item.value" :value="item.value">{{ item.label }}</option></select></label>
          <label v-for="field in spawnVisualFields" :key="`spawn-visual-${field}`" class="spawn-visual"><span>{{ field }}</span><input v-model.number="spawn.visual.dimensions[field]" type="number" min="0" step="any"></label>
          <label class="spawn-visual"><span>Orient</span><select v-model="spawn.visual.orientation.mode"><option v-for="item in visualOrientationModes" :key="item.value" :value="item.value">{{ item.label }}</option></select></label>
          <label class="spawn-visual"><span>Axis</span><select v-model="spawn.visual.orientation.forward_axis"><option v-for="item in visualForwardAxes" :key="item.value" :value="item.value">{{ item.label }}</option></select></label>
          <label v-if="spawnVisualNeedsEuler" class="spawn-visual"><span>Yaw deg</span><input v-model.number="spawn.visual.orientation.yaw" type="number" step="any"></label>
          <label v-if="spawnVisualNeedsEuler" class="spawn-visual"><span>Pitch deg</span><input v-model.number="spawn.visual.orientation.pitch" type="number" step="any"></label>
          <label v-if="spawnVisualNeedsEuler" class="spawn-visual"><span>Roll deg</span><input v-model.number="spawn.visual.orientation.roll" type="number" step="any"></label>
          <button type="button" @click="sendAddBodyCommand">Create</button>
        </div>
        </section>
      </div>

      <div class="grid-stack-item" gs-id="maneuver" gs-x="7" gs-y="10" gs-w="5" gs-h="4" gs-min-w="4" gs-min-h="3">
        <section class="grid-stack-item-content panel maneuver-panel">
        <div class="chart-header"><span>Maneuver</span></div>
        <div class="maneuver-grid">
          <label><span>Target</span><select v-model.number="maneuver.targetIdx"><option :value="null">dynamic body</option><option v-for="body in maneuverTargets" :key="body.idx" :value="body.idx">{{ body.id }}</option></select></label>
          <label><span>Central</span><select v-model="maneuver.centralBody"><option v-for="body in gmatCentralBodies" :key="body" :value="body">{{ body }}</option></select></label>
          <label><span>Axes</span><select v-model="maneuver.axes"><option value="VNB">VNB</option><option value="LVLH">LVLH</option><option value="MJ2000Eq">MJ2000Eq</option></select></label>
          <label><span>Duration {{ timeUnit }}</span><input v-model.number="maneuver.duration" type="number" min="0" step="any"></label>
          <label><span>Thrust N</span><input v-model.number="maneuver.thrust" type="number" min="0" step="any"></label>
          <label><span>Isp s</span><input v-model.number="maneuver.isp" type="number" min="0" step="any"></label>
          <label><span>Dry kg</span><input v-model.number="maneuver.dryMass" type="number" min="0" step="any"></label>
          <label><span>Fuel kg</span><input v-model.number="maneuver.fuelMass" type="number" min="0" step="any"></label>
          <label><span>Dir X</span><input v-model.number="maneuver.direction.x" type="number" step="any"></label>
          <label><span>Dir Y</span><input v-model.number="maneuver.direction.y" type="number" step="any"></label>
          <label><span>Dir Z</span><input v-model.number="maneuver.direction.z" type="number" step="any"></label>
          <label><span>Samples</span><input v-model.number="maneuver.samples" type="number" min="2" max="4096" step="1"></label>
        </div>
        <div class="maneuver-actions">
          <button class="tool-button" type="button" @click="useFocusForManeuver">Use Focus</button>
          <button class="tool-button" type="button" :disabled="!canSendManeuver" @click="sendManeuverPreview">Preview</button>
          <button class="tool-button primary" type="button" :disabled="!canCommitManeuver" @click="sendManeuverCommit">Commit</button>
        </div>
        <div class="maneuver-status" :data-state="maneuver.status">
          <span>{{ maneuverStatusText }}</span>
          <span v-if="maneuver.lastResult?.burn_id">burn {{ maneuver.lastResult.burn_id }}</span>
        </div>
        <div v-if="maneuver.lastResult?.ok" class="maneuver-result">
          <span>fuel {{ fmt(maneuver.lastResult.fuel_used_kg, 4) }} kg</span>
          <span>mass {{ fmt(maneuver.lastResult.final_state?.mass_kg, 4) }} kg</span>
          <span>end {{ fmtTime(maneuver.lastResult.end_time ?? (maneuver.lastResult.time + maneuver.lastResult.duration_s), 4) }} {{ timeUnit }}</span>
          <span>v {{ fmtVelocity(maneuverFinalSpeed, 4) }} {{ distanceUnit }}/{{ timeUnit }}</span>
        </div>
        <div v-if="maneuver.error" class="maneuver-error">{{ maneuver.error }}</div>
        </section>
      </div>

      <div class="grid-stack-item" gs-id="events" gs-x="7" gs-y="14" gs-w="5" gs-h="3" gs-min-w="3" gs-min-h="2">
        <section class="grid-stack-item-content panel event-panel">
        <div class="chart-header"><span>Events</span></div>
        <div ref="eventLog" class="event-log">
          <div v-for="(evt, index) in recentEvents" :key="index" class="evt">
            <span class="t">{{ eventLabel(evt) }}</span>
            <span class="detail">{{ eventDetail(evt) }}</span>
          </div>
        </div>
        </section>
      </div>
    </section>
  </main>

  <div v-if="bodyMenu.open" class="body-context-menu" :style="{ left: bodyMenu.x + 'px', top: bodyMenu.y + 'px' }">
    <button type="button" @click="focusMenuBody">聚焦视角</button>
    <button type="button" @click="referenceMenuBody">设置为参考系</button>
    <button type="button" @click="openVisualEditorFromMenu">Edit Visual</button>
    <label class="body-context-select" @mousedown.stop @click.stop>
      <span>Display frame</span>
      <select :value="bodyMenuDisplayFrameValue" @change="setBodyMenuDisplayFrame($event.target.value)">
        <option value="auto">Auto</option>
        <option value="inertial">Inertial</option>
        <option v-for="body in bodyMenuReferenceOptions" :key="body.idx" :value="`body:${body.idx}`">{{ body.id }}</option>
      </select>
    </label>
  </div>

  <div v-if="visualEditor.open" class="modal-backdrop" @click.self="closeVisualEditor">
    <section class="visual-modal panel">
      <div class="chart-header">
        <span>Visual {{ visualEditor.bodyId }}</span>
        <button class="tool-button" type="button" @click="closeVisualEditor">Close</button>
      </div>
      <div v-if="visualEditor.draft" class="visual-form">
        <label><span>Geometry</span><select v-model="visualEditor.draft.geometry"><option v-for="item in visualGeometries" :key="item.value" :value="item.value">{{ item.label }}</option></select></label>
        <label v-for="field in editorVisualFields" :key="`editor-visual-${field}`"><span>{{ field }} {{ distanceUnit }}</span><input v-model.number="visualEditor.draft.dimensions[field]" type="number" min="0" step="any"></label>
        <label><span>Orient</span><select v-model="visualEditor.draft.orientation.mode"><option v-for="item in visualOrientationModes" :key="item.value" :value="item.value">{{ item.label }}</option></select></label>
        <label><span>Axis</span><select v-model="visualEditor.draft.orientation.forward_axis"><option v-for="item in visualForwardAxes" :key="item.value" :value="item.value">{{ item.label }}</option></select></label>
        <label v-if="visualEditorNeedsEuler"><span>Yaw deg</span><input v-model.number="visualEditor.draft.orientation.yaw" type="number" step="any"></label>
        <label v-if="visualEditorNeedsEuler"><span>Pitch deg</span><input v-model.number="visualEditor.draft.orientation.pitch" type="number" step="any"></label>
        <label v-if="visualEditorNeedsEuler"><span>Roll deg</span><input v-model.number="visualEditor.draft.orientation.roll" type="number" step="any"></label>
        <div class="visual-actions">
          <button class="tool-button" type="button" @click="resetVisualDraft">Sphere</button>
          <button class="tool-button primary" type="button" @click="saveVisualEditor">Save</button>
        </div>
      </div>
    </section>
  </div>
</template>

<script>
import Chart from "chart.js/auto";
import { GridStack } from "gridstack";
import "gridstack/dist/gridstack.min.css";
import ThreeOrbitView from "./components/ThreeOrbitView.vue";
import StreamStoreWorker from "./workers/streamStore.worker.js?worker";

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
const GROUP_COLORS = {
  star: "#ffd700",
  planet: "#58a6ff",
  dwarf_planet: "#c9d1d9",
  moon: "#a5d6ff",
  asteroid: "#d29922",
  kbo: "#79c0ff",
  ship: "#f778ba",
  probe: "#7ee787",
  debris: "#d2a8ff",
  unknown: "#8b949e",
};
const VISUAL_GEOMETRIES = [
  { value: "sphere", label: "sphere" },
  { value: "box", label: "box" },
  { value: "cone", label: "cone" },
  { value: "cylinder", label: "cylinder" },
  { value: "capsule", label: "capsule" },
  { value: "disk", label: "disk" },
];
const VISUAL_ORIENTATION_MODES = [
  { value: "velocity", label: "velocity" },
  { value: "velocity_reverse", label: "reverse" },
  { value: "orbit_normal", label: "orbit normal" },
  { value: "orbit_normal_reverse", label: "normal reverse" },
  { value: "euler", label: "euler" },
];
const VISUAL_FORWARD_AXES = [
  { value: "+z", label: "+Z" },
  { value: "-z", label: "-Z" },
  { value: "+x", label: "+X" },
  { value: "-x", label: "-X" },
  { value: "+y", label: "+Y" },
  { value: "-y", label: "-Y" },
];
const VISUAL_DIMENSION_FIELDS = {
  sphere: ["radius"],
  box: ["width", "height", "depth"],
  cone: ["radius", "height"],
  cylinder: ["radius", "height"],
  capsule: ["radius", "height"],
  disk: ["radius", "thickness"],
};
const GROUP_ORDER = ["star", "planet", "dwarf_planet", "moon", "asteroid", "kbo", "ship", "probe", "debris", "unknown"];
const MANEUVER_GROUPS = new Set(["ship", "probe", "debris"]);
const GMAT_CENTRAL_BODIES = ["Earth", "Luna", "Mars", "Sun", "Jupiter", "Saturn"];
const GROUP_LABELS = {
  star: "恒星 Star",
  planet: "行星 Planet",
  dwarf_planet: "矮行星 Dwarf Planet",
  moon: "卫星 Moon",
  asteroid: "小行星 Asteroid",
  kbo: "柯伊伯带 KBO",
  ship: "飞船 Ship",
  probe: "探测器 Probe",
  debris: "碎片 Debris",
  unknown: "未知",
};
const FUTURE_HORIZON_MAX = 31536000;
const FUTURE_HORIZON_DEFAULT_VERSION = "2";
const OLD_DEFAULT_FUTURE_HORIZON = 3600;
const FUTURE_REFRESH_DEFAULT = 3600;
const FUTURE_REFRESH_MIN = 60;
const FUTURE_SAMPLES_MAX = 8192;
const FUTURE_MAX_POINTS_DEFAULT = 24000;
const FUTURE_MAX_POINTS_COMMAND_MAX = 500000;
const FUTURE_AUTO_POINTS_PER_CYCLE = 96;
const VIEWER_UPDATE_INTERVAL_MS = 50;
const TABLE_REFRESH_HZ_DEFAULT = 4;
const SYNC_CHANNEL_NAME = "cde2.dashboard.sync.v1";
const SYNC_THROTTLE_MS = 80;
const CAMERA_SYNC_THROTTLE_MS = 80;
const SNAPSHOT_RESPONSE_WAIT_MS = 1500;
const PANEL_LAYOUT_STORAGE_KEY = "cde2.panelLayout.v2";
const DEFAULT_PANEL_LAYOUT = [
  { id: "trajectory", x: 0, y: 0, w: 7, h: 3 },
  { id: "bodies", x: 0, y: 3, w: 7, h: 7 },
  { id: "orbit", x: 7, y: 0, w: 5, h: 5 },
  { id: "spawn", x: 7, y: 5, w: 5, h: 5 },
  { id: "energy", x: 0, y: 10, w: 7, h: 3 },
  { id: "maneuver", x: 7, y: 10, w: 5, h: 4 },
  { id: "events", x: 7, y: 14, w: 5, h: 3 },
];

function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function makeWindowId() {
  const random = Math.random().toString(36).slice(2);
  return `win_${Date.now().toString(36)}_${random}`;
}

function isViewerMode() {
  return new URLSearchParams(window.location.search).get("viewer") === "1";
}

const UTCG_MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const UTCG_MONTHS = Object.freeze(UTCG_MONTH_LABELS.reduce((out, label, index) => {
  out[label.toLowerCase()] = index;
  return out;
}, {}));

function parseUtcGregorianMillis(value) {
  const match = String(value || "").trim().match(/^(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})\s+(\d{1,2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?$/);
  if (!match) return null;
  const month = UTCG_MONTHS[match[2].slice(0, 3).toLowerCase()];
  if (month == null) return null;
  const day = Number(match[1]);
  const year = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = Number(match[6]);
  const millis = Number(`${match[7] || ""}000`.slice(0, 3));
  const stamp = Date.UTC(year, month, day, hour, minute, second, millis);
  const dt = new Date(stamp);
  if (
    dt.getUTCFullYear() !== year ||
    dt.getUTCMonth() !== month ||
    dt.getUTCDate() !== day ||
    dt.getUTCHours() !== hour ||
    dt.getUTCMinutes() !== minute ||
    dt.getUTCSeconds() !== second
  ) {
    return null;
  }
  return stamp;
}

function formatUtcGregorianMillis(value) {
  const dt = new Date(value);
  if (!Number.isFinite(dt.getTime())) return "";
  return `${String(dt.getUTCDate()).padStart(2, "0")} ${UTCG_MONTH_LABELS[dt.getUTCMonth()]} ${dt.getUTCFullYear()} ${String(dt.getUTCHours()).padStart(2, "0")}:${String(dt.getUTCMinutes()).padStart(2, "0")}:${String(dt.getUTCSeconds()).padStart(2, "0")}.${String(dt.getUTCMilliseconds()).padStart(3, "0")}`;
}

function parseAbsoluteMillis(value) {
  const text = String(value || "").trim();
  if (!text) return null;
  const utcGregorian = parseUtcGregorianMillis(text.replace(/\s+UTC$/i, ""));
  if (utcGregorian != null) return utcGregorian;
  let raw = text;
  if (/\s+UTC$/i.test(raw)) raw = raw.replace(/\s+UTC$/i, "");
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) raw = `${raw}T00:00:00Z`;
  else {
    if (!raw.includes("T") && raw.includes(" ")) raw = raw.replace(" ", "T");
    if (!/(z|[+-]\d{2}:?\d{2})$/i.test(raw)) raw = `${raw}Z`;
  }
  const iso = Date.parse(raw);
  return Number.isFinite(iso) ? iso : null;
}

function parseDurationSeconds(value) {
  const text = String(value || "").trim().toLowerCase();
  const match = text.match(/^\+?\s*(-?\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)?$/);
  if (!match) return null;
  const amount = Number(match[1]);
  if (!Number.isFinite(amount)) return null;
  const unit = match[2] || "s";
  const factor = unit.startsWith("d") ? 86400 : unit.startsWith("h") ? 3600 : unit.startsWith("m") ? 60 : 1;
  return amount * factor;
}

export default {
  components: { ThreeOrbitView },
  data() {
    return {
      wsStatus: "disconnected",
      distanceUnit: "km",
      timeUnit: "s",
      sceneDistanceUnit: "km",
      runtimeTimingDraft: { timeScale: 1, outputFps: 30 },
      runtimeTimingEditing: { timeScale: false, outputFps: false },
      runtimePaused: false,
      runtimeLastPositiveScale: 1,
      runtimeSeekInput: "",
      runtimeSeekPreview: { targetTime: null, count: null, error: "", pending: false },
      runtimeSeekPreviewLastTarget: null,
      runtimeSeekPreviewSuppressText: "",
      filterText: "",
      sceneVersion: 0,
      sceneUpdateTimer: null,
      lastSceneUpdateAt: 0,
      layoutGrid: null,
      layoutSaveTimer: null,
      energyChart: null,
      futureSettingsTimer: null,
      spawnCounter: 1,
      previousDistanceUnit: "km",
      previousTimeUnit: "s",
      streamWorker: null,
      viewerFrame: null,
      lastEnergyCount: 0,
      isViewerWindow: isViewerMode(),
      syncChannel: null,
      syncWindowId: makeWindowId(),
      syncVersion: 0,
      syncPeerVersions: {},
      pendingSnapshotRequestId: null,
      pendingSnapshotResponderId: null,
      pendingSnapshotTimer: null,
      pendingExportRequestId: null,
      pendingExportTargetId: null,
      lastBroadcastAt: 0,
      syncBroadcastTimer: null,
      applyingRemoteSync: false,
      cameraState: null,
      lastCameraBroadcastAt: 0,
      cameraBroadcastTimer: null,
      trajectoryDraft: {
        futureHorizon: 0,
        futureSamples: 720,
        futureSamplingMode: "manual",
        futurePeriodCycles: 1,
        futurePeriodPoints: 500,
        futureRefresh: 0,
        futureSmooth: true,
        maxTrail: 300,
        trailSampleInterval: 1,
        historySamplingMode: "manual",
        historyPeriodPoints: 500,
        historyNearAge: 0,
        historyMidAge: 0,
        historyMidInterval: 0,
        historyFarInterval: 0,
        historyCompactEnabled: true,
        tableRefreshHz: TABLE_REFRESH_HZ_DEFAULT,
      },
      bodyMenu: { open: false, x: 0, y: 0, idx: null },
      visualEditor: {
        open: false,
        idx: null,
        bodyId: "",
        draft: null,
      },
      state: {
        bodies: [],
        bodyState: {},
        bodyOrbit: {},
        displayBodyState: {},
        displayBodyOrbit: {},
        displayFrames: {},
        displayFrameOverrides: {},
        streamInfo: {},
        runtimeTiming: { time_scale: 1, output_fps: 30, dt_out: 1 / 30, paused: false },
        simTime: 0,
        G: 1.0,
        projection: "xy",
        trails: {},
        totalHistoryPoints: 0,
        maxTrail: 300,
        trailSampleInterval: 1,
        tableRefreshHz: TABLE_REFRESH_HZ_DEFAULT,
        historyCompactEnabled: true,
        historyNearAge: 300,
        historyMidAge: 3600,
        historyMidInterval: 10,
        historyFarInterval: 60,
        nextHistoryCompactT: 0,
        futureTrails: {},
        futureHorizon: 86400,
        futureSamples: 720,
        futureRefresh: 3600,
        futureSmooth: true,
        futureAvailableHorizon: 0,
        futureSourceTime: 0,
        futureDt: 0,
        energyHistory: [],
        events: [],
        groupCollapsed: {},
        trajectorySelection: {},
        trajectoryOverrides: {},
        focusBodyIdx: null,
        referenceBodyIdx: null,
        viewExtentOverride: null,
        sortCol: null,
        sortAsc: true,
        ws: null,
      },
      spawn: {
        id: "probe_1",
        group: "probe",
        mode: "orbit",
        frame: "reference",
        radius: 0.02,
        a: 1,
        e: 0,
        inc: 0,
        raan: 0,
        argp: 0,
        phi: 0,
        time: 0,
        x: 0,
        y: 0,
        z: 0,
        vx: 0,
        vy: 0,
        vz: 0,
        visual: {
          geometry: "sphere",
          dimensions: {
            radius: 0.02,
            width: 0.04,
            height: 0.08,
            depth: 0.04,
            thickness: 0.004,
          },
          orientation: {
            mode: "velocity",
            forward_axis: "+z",
            yaw: 0,
            pitch: 0,
            roll: 0,
          },
        },
      },
      maneuver: {
        targetIdx: null,
        centralBody: "Earth",
        axes: "VNB",
        duration: 60,
        thrust: 1000,
        isp: 300,
        dryMass: 850,
        fuelMass: 100,
        direction: { x: 1, y: 0, z: 0 },
        samples: 64,
        status: "idle",
        error: "",
        lastResult: null,
        pendingCommand: "",
      },
      columns: [
        { key: "m", label: "Mass", group: "基础", fmt: (v) => this.fmt(v, 3) },
        { key: "r", label: "Radius", group: "基础", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "x", label: "x", group: "Pos", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "y", label: "y", group: "Pos", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "z", label: "z", group: "Pos", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "vx", label: "vx", group: "Vel", unit: "velocity", fmt: (v) => this.fmtVelocity(v, 4) },
        { key: "vy", label: "vy", group: "Vel", unit: "velocity", fmt: (v) => this.fmtVelocity(v, 4) },
        { key: "vz", label: "vz", group: "Vel", unit: "velocity", fmt: (v) => this.fmtVelocity(v, 4) },
        { key: "ax", label: "a.x", group: "Acceleration", unit: "acceleration", fmt: (v) => this.fmtAcceleration(v, 4) },
        { key: "ay", label: "a.y", group: "Acceleration", unit: "acceleration", fmt: (v) => this.fmtAcceleration(v, 4) },
        { key: "az", label: "a.z", group: "Acceleration", unit: "acceleration", fmt: (v) => this.fmtAcceleration(v, 4) },
        { key: "ngax", label: "a.x", group: "Non-Gravity Acc", unit: "acceleration", fmt: (v) => this.fmtAcceleration(v, 4) },
        { key: "ngay", label: "a.y", group: "Non-Gravity Acc", unit: "acceleration", fmt: (v) => this.fmtAcceleration(v, 4) },
        { key: "ngaz", label: "a.z", group: "Non-Gravity Acc", unit: "acceleration", fmt: (v) => this.fmtAcceleration(v, 4) },
        { key: "a", label: "a", group: "Orbit", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "e", label: "e", group: "Orbit", fmt: (v) => this.fmt(v, 4) },
        { key: "inc", label: "i", group: "Orbit", unit: "angle", fmt: (v) => this.fmtAngle(v, 4) },
        { key: "Omega", label: "RAAN", group: "Orbit", unit: "angle", fmt: (v) => this.fmtAngle(v, 4) },
        { key: "omega", label: "argp", group: "Orbit", unit: "angle", fmt: (v) => this.fmtAngle(v, 4) },
        { key: "f", label: "nu", group: "Orbit", unit: "angle", fmt: (v) => this.fmtAngle(v, 4) },
        { key: "P", label: "Period", group: "Derived", unit: "time", fmt: (v) => this.fmtTime(v, 3) },
        { key: "h_orb", label: "h", group: "Derived", unit: "angularMomentum", fmt: (v) => this.fmtAngularMomentum(v, 4) },
        { key: "d", label: "d", group: "Derived", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "r_peri", label: "r_peri", group: "Apsis", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "r_apo", label: "r_apo", group: "Apsis", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
        { key: "rhill", label: "r_Hill", group: "Apsis", unit: "distance", fmt: (v) => this.fmtDistance(v, 4) },
      ],
    };
  },
  computed: {
    groupColors() { return GROUP_COLORS; },
    distanceUnits() { return Object.keys(DISTANCE_UNIT_KM); },
    timeUnits() { return Object.keys(TIME_UNIT_SECONDS); },
    gmatCentralBodies() { return GMAT_CENTRAL_BODIES; },
    visualGeometries() { return VISUAL_GEOMETRIES; },
    visualOrientationModes() { return VISUAL_ORIENTATION_MODES; },
    visualForwardAxes() { return VISUAL_FORWARD_AXES; },
    spawnVisualFields() { return this.visualDimensionFields(this.spawn.visual?.geometry); },
    editorVisualFields() { return this.visualDimensionFields(this.visualEditor.draft?.geometry); },
    visualEditorNeedsEuler() { return this.visualEditor.draft?.orientation?.mode === "euler"; },
    spawnVisualNeedsEuler() { return this.spawn.visual?.orientation?.mode === "euler"; },
    dataColumns() { return this.columns; },
    bodyMenuDisplayFrameValue() {
      if (this.bodyMenu.idx == null) return "auto";
      const override = this.state.displayFrameOverrides[String(this.bodyMenu.idx)];
      if (!override || override.mode === "auto") return "auto";
      if (override.mode === "inertial") return "inertial";
      if (override.mode === "body" && override.refIdx != null) return `body:${override.refIdx}`;
      return "auto";
    },
    bodyMenuReferenceOptions() {
      return this.state.bodies.filter((body) => !this.sameBodyIndex(body.idx, this.bodyMenu.idx));
    },
    headerGroups() {
      const out = [];
      for (const col of this.columns) {
        const last = out[out.length - 1];
        if (last && last.label === col.group) last.count += 1;
        else out.push({ key: `${col.group}-${out.length}`, label: col.group || "", count: 1 });
      }
      return out;
    },
    simTimeLabel() {
      if (!Number.isFinite(this.state.simTime)) return "t = --";
      const relative = `t = ${this.fmt(this.rawTimeToDisplay(this.state.simTime), 4)} ${this.timeUnit}`;
      const absolute = this.utcGregorianAt(this.state.simTime);
      return absolute ? `${absolute} UTCG | ${relative}` : relative;
    },
    runtimeTimingLabel() {
      const timing = this.state.runtimeTiming || {};
      const scale = Number(timing.time_scale);
      const fps = Number(timing.output_fps);
      const paused = Boolean(timing.paused);
      const scaleText = Number.isFinite(scale) ? `${this.fmt(scale, 4)}x` : "--";
      const fpsText = Number.isFinite(fps) ? `${this.fmt(fps, 3)} fps` : "--";
      return `${paused ? "paused" : "run"} ${scaleText} @ ${fpsText}`;
    },
    runtimeSeekPreviewLabel() {
      const preview = this.runtimeSeekPreview || {};
      if (preview.error) return `Preview: ${preview.error}`;
      const target = Number(preview.targetTime);
      if (!Number.isFinite(target)) return "";
      const targetText = `${this.fmt(this.rawTimeToDisplay(target), 4)} ${this.timeUnit}`;
      if (preview.pending || preview.count == null) return `Preview ${targetText}`;
      if (Number(preview.count) > 0) return `Preview ${targetText} · ${preview.count} bodies`;
      return `Preview unavailable at ${targetText}`;
    },
    bodyInfoLabel() {
      return `${this.state.bodies.length} bodies | G=${this.state.G} | ${this.distanceUnit}/${this.timeUnit}`;
    },
    visibleGroups() {
      const groups = {};
      for (const meta of this.state.bodies) {
        const group = this.bodyGroup(meta);
        if (!groups[group]) groups[group] = [];
        groups[group].push(meta);
      }
      return GROUP_ORDER.map((key) => {
        let members = groups[key] || [];
        if (this.filterText) {
          const filter = this.filterText.toLowerCase();
          members = members.filter((m) => String(m.id || "").toLowerCase().includes(filter));
        }
        members = this.sortedMembers(members);
        return { key, label: GROUP_LABELS[key] || key, color: GROUP_COLORS[key] || GROUP_COLORS.unknown, members };
      }).filter((group) => group.members.length > 0);
    },
    totalHistoryPoints() {
      return Number(this.state.totalHistoryPoints) || 0;
    },
    trajectorySelectedCount() {
      return Object.values(this.state.trajectorySelection).filter(Boolean).length;
    },
    trajectoryPeriodControlsEnabled() {
      return this.trajectorySelectedCount > 0;
    },
    selectedTrajectoryPeriods() {
      return this.trajectorySelectedIndexes()
        .map((idx) => this.orbitPeriodSeconds(idx))
        .filter((period) => Number.isFinite(period) && period > 0);
    },
    futurePeriodPreview() {
      if (!this.trajectoryPeriodControlsEnabled) return "select bodies";
      const periods = this.selectedTrajectoryPeriods;
      if (!periods.length) return "no valid period";
      const cycles = this.normalizedFuturePeriodCycles();
      const points = this.normalizedFuturePeriodPoints();
      const samples = this.futureSamplesFromPeriod(cycles, points);
      const horizons = periods.map((period) => this.futureHorizonFromPeriod(period, cycles));
      return `horizon ${this.formatDisplayTimeRange(horizons)} | samples ${samples}`;
    },
    historyPeriodPreview() {
      if (!this.trajectoryPeriodControlsEnabled) return "select bodies";
      const periods = this.selectedTrajectoryPeriods;
      if (!periods.length) return "no valid period";
      const points = this.normalizedHistoryPeriodPoints();
      const intervals = periods.map((period) => this.trailIntervalFromPeriod(period, points));
      return `Trail dt ${this.formatDisplayTimeRange(intervals)}`;
    },
    recentEvents() {
      return this.state.events.slice(-50);
    },
    maneuverTargets() {
      return this.state.bodies.filter((body) => {
        const group = this.bodyGroup(body);
        const tags = body.tags && typeof body.tags === "object" ? body.tags : {};
        return MANEUVER_GROUPS.has(group) && tags.dynamic === true && tags.rail_overlay === true;
      });
    },
    selectedManeuverTarget() {
      return this.maneuverTargets.find((body) => this.sameBodyIndex(body.idx, this.maneuver.targetIdx)) || null;
    },
    canSendManeuver() {
      return Boolean(this.selectedManeuverTarget && this.state.ws && this.state.ws.readyState === WebSocket.OPEN && this.maneuver.status !== "pending");
    },
    canCommitManeuver() {
      return this.canSendManeuver && this.maneuver.lastResult?.ok && this.maneuver.lastResult?.command === "plan_finite_burn";
    },
    maneuverStatusText() {
      if (this.maneuver.status === "pending") return `pending ${this.maneuver.pendingCommand || "maneuver"}`;
      if (this.maneuver.status === "active") return "burn active";
      if (this.maneuver.status === "complete") return "burn complete";
      if (this.maneuver.status === "error") return "maneuver failed";
      if (this.maneuver.lastResult?.ok) return `${this.maneuver.lastResult.command === "commit_finite_burn" ? "committed" : "preview ready"}`;
      return this.selectedManeuverTarget ? "ready" : "select dynamic body";
    },
    maneuverFinalSpeed() {
      const final = this.maneuver.lastResult?.final_state || {};
      const vx = Number(final.vx) || 0;
      const vy = Number(final.vy) || 0;
      const vz = Number(final.vz) || 0;
      return Math.sqrt(vx * vx + vy * vy + vz * vz);
    },
    displayFutureMax() { return this.unitInputText(this.rawTimeToDisplay(FUTURE_HORIZON_MAX)); },
    displayMinuteStep() { return this.unitInputText(Math.max(this.rawTimeToDisplay(60), 1.0e-9)); },
    displaySecondStep() { return this.unitInputText(Math.max(this.rawTimeToDisplay(1), 1.0e-9)); },
    displayRefreshMin() { return this.unitInputText(Math.max(this.rawTimeToDisplay(FUTURE_REFRESH_MIN), 1.0e-9)); },
    futureHorizonDisplay() { return this.unitInputText(this.rawTimeToDisplay(this.state.futureHorizon)); },
    futureRefreshDisplay() { return this.unitInputText(this.rawTimeToDisplay(this.state.futureRefresh)); },
    trailSampleDisplay() { return this.unitInputText(this.rawTimeToDisplay(this.state.trailSampleInterval)); },
    historyNearDisplay() { return this.unitInputText(this.rawTimeToDisplay(this.state.historyNearAge)); },
    historyMidDisplay() { return this.unitInputText(this.rawTimeToDisplay(this.state.historyMidAge)); },
    historyMidIntervalDisplay() { return this.unitInputText(this.rawTimeToDisplay(this.state.historyMidInterval)); },
    historyFarIntervalDisplay() { return this.unitInputText(this.rawTimeToDisplay(this.state.historyFarInterval)); },
  },
  watch: {
    runtimeSeekInput() {
      this.runtimeSeekPreviewSuppressText = "";
      this.refreshRuntimeSeekPreview();
    },
    "state.simTime"() {
      this.refreshRuntimeSeekPreview();
    },
    "state.streamInfo"() {
      this.refreshRuntimeSeekPreview();
    },
  },
  mounted() {
    this.restoreSettings();
    this.initStreamWorker();
    this.initEnergyChart();
    this.initPanelLayout();
    this.initWindowSync();
    this.connect();
    document.addEventListener("click", this.hideBodyMenu);
    document.addEventListener("keydown", this.handleDocumentKeydown);
  },
  beforeUnmount() {
    document.removeEventListener("click", this.hideBodyMenu);
    document.removeEventListener("keydown", this.handleDocumentKeydown);
    if (this.sceneUpdateTimer != null) clearTimeout(this.sceneUpdateTimer);
    if (this.layoutSaveTimer != null) clearTimeout(this.layoutSaveTimer);
    if (this.syncBroadcastTimer != null) clearTimeout(this.syncBroadcastTimer);
    if (this.cameraBroadcastTimer != null) clearTimeout(this.cameraBroadcastTimer);
    if (this.pendingSnapshotTimer != null) clearTimeout(this.pendingSnapshotTimer);
    if (this.syncChannel) this.syncChannel.close();
    if (this.state.ws) this.state.ws.close();
    if (this.layoutGrid) this.layoutGrid.destroy(false);
    if (this.streamWorker) this.streamWorker.terminate();
    if (this.energyChart) this.energyChart.destroy();
  },
  methods: {
    clamp,
    restoreSettings() {
      this.distanceUnit = this.storedValue("cde2.distanceUnit", "km", DISTANCE_UNIT_KM);
      this.timeUnit = this.storedValue("cde2.timeUnit", "s", TIME_UNIT_SECONDS);
      this.previousDistanceUnit = this.distanceUnit;
      this.previousTimeUnit = this.timeUnit;
      this.state.maxTrail = clamp(Math.round(Number(localStorage.getItem("cde2.trailLength")) || this.state.maxTrail), 1, 20000);
      this.state.trailSampleInterval = clamp(Number(localStorage.getItem("cde2.trailSampleInterval")) || this.state.trailSampleInterval, 0, FUTURE_HORIZON_MAX);
      this.state.tableRefreshHz = clamp(Number(localStorage.getItem("cde2.tableRefreshHz")) || this.state.tableRefreshHz, 0.2, 60);
      this.state.historyCompactEnabled = localStorage.getItem("cde2.historyCompactEnabled") == null ? true : localStorage.getItem("cde2.historyCompactEnabled") === "1";
      this.state.historyNearAge = this.storedNumber("cde2.historyNearAge", this.state.historyNearAge);
      this.state.historyMidAge = this.storedNumber("cde2.historyMidAge", this.state.historyMidAge);
      this.state.historyMidInterval = this.storedNumber("cde2.historyMidInterval", this.state.historyMidInterval);
      this.state.historyFarInterval = this.storedNumber("cde2.historyFarInterval", this.state.historyFarInterval);
      const storedFuture = localStorage.getItem("cde2.futureHorizon");
      const storedVersion = localStorage.getItem("cde2.futureHorizonDefaultVersion");
      if (storedFuture != null && (storedVersion === FUTURE_HORIZON_DEFAULT_VERSION || Number(storedFuture) !== OLD_DEFAULT_FUTURE_HORIZON)) {
        this.state.futureHorizon = clamp(Math.round(Number(storedFuture) || this.state.futureHorizon), 0, FUTURE_HORIZON_MAX);
      }
      localStorage.setItem("cde2.futureHorizonDefaultVersion", FUTURE_HORIZON_DEFAULT_VERSION);
      this.state.futureSamples = clamp(Math.round(Number(localStorage.getItem("cde2.futureSamples")) || this.state.futureSamples), 16, FUTURE_SAMPLES_MAX);
      this.state.futureRefresh = clamp(Math.round(Number(localStorage.getItem("cde2.futureRefresh")) || this.state.futureRefresh), FUTURE_REFRESH_MIN, FUTURE_HORIZON_MAX);
      this.state.futureSmooth = localStorage.getItem("cde2.futureSmooth") == null ? true : localStorage.getItem("cde2.futureSmooth") === "1";
      this.loadTrajectoryDraftFromGlobal();
    },
    initStreamWorker() {
      this.streamWorker = new StreamStoreWorker();
      this.streamWorker.onmessage = (event) => this.handleWorkerMessage(event.data);
      this.syncWorkerSettings(true);
      this.refreshRuntimeSeekPreview();
    },
    initPanelLayout() {
      if (this.isViewerWindow || !this.$refs.layoutGrid) return;
      this.layoutGrid = GridStack.init({
        column: 12,
        cellHeight: 84,
        margin: 8,
        float: false,
        animate: true,
        draggable: { handle: ".chart-header" },
        resizable: { handles: "e,se,s,sw,w" },
        disableOneColumnMode: false,
        oneColumnSize: 760,
      }, this.$refs.layoutGrid);
      this.restorePanelLayout();
      this.layoutGrid.on("change dragstop resizestop", () => {
        this.schedulePanelLayoutSave();
        this.bumpScene();
        this.$nextTick(() => this.$refs.orbitView?.updateScene());
      });
    },
    normalizePanelLayout(layout) {
      if (!Array.isArray(layout)) return DEFAULT_PANEL_LAYOUT;
      const defaults = new Map(DEFAULT_PANEL_LAYOUT.map((item) => [item.id, item]));
      const out = [];
      for (const raw of layout) {
        if (!raw || !defaults.has(raw.id)) continue;
        const fallback = defaults.get(raw.id);
        out.push({
          id: raw.id,
          x: Math.max(0, Number(raw.x ?? fallback.x) || 0),
          y: Math.max(0, Number(raw.y ?? fallback.y) || 0),
          w: clamp(Math.round(Number(raw.w ?? fallback.w) || fallback.w), 1, 12),
          h: Math.max(1, Math.round(Number(raw.h ?? fallback.h) || fallback.h)),
        });
      }
      for (const item of DEFAULT_PANEL_LAYOUT) {
        if (!out.some((candidate) => candidate.id === item.id)) out.push({ ...item });
      }
      return out;
    },
    restorePanelLayout() {
      if (!this.layoutGrid) return;
      let layout = DEFAULT_PANEL_LAYOUT;
      try {
        layout = this.normalizePanelLayout(JSON.parse(localStorage.getItem(PANEL_LAYOUT_STORAGE_KEY) || "null"));
      } catch {
        layout = DEFAULT_PANEL_LAYOUT;
      }
      this.applyPanelLayout(layout);
    },
    applyPanelLayout(layout) {
      if (!this.layoutGrid) return;
      for (const item of this.normalizePanelLayout(layout)) {
        const element = this.$refs.layoutGrid.querySelector(`.grid-stack-item[gs-id="${item.id}"]`);
        if (element) this.layoutGrid.update(element, { x: item.x, y: item.y, w: item.w, h: item.h });
      }
    },
    currentPanelLayout() {
      if (!this.layoutGrid || !this.$refs.layoutGrid) return DEFAULT_PANEL_LAYOUT;
      return Array.from(this.$refs.layoutGrid.querySelectorAll(".grid-stack-item")).map((element) => ({
        id: element.getAttribute("gs-id"),
        x: Number(element.getAttribute("gs-x")) || 0,
        y: Number(element.getAttribute("gs-y")) || 0,
        w: Number(element.getAttribute("gs-w")) || 1,
        h: Number(element.getAttribute("gs-h")) || 1,
      })).filter((item) => item.id);
    },
    schedulePanelLayoutSave() {
      if (this.layoutSaveTimer != null) clearTimeout(this.layoutSaveTimer);
      this.layoutSaveTimer = setTimeout(() => {
        this.layoutSaveTimer = null;
        localStorage.setItem(PANEL_LAYOUT_STORAGE_KEY, JSON.stringify(this.currentPanelLayout()));
      }, 120);
    },
    resetPanelLayout() {
      if (!this.layoutGrid) return;
      this.applyPanelLayout(DEFAULT_PANEL_LAYOUT);
      localStorage.removeItem(PANEL_LAYOUT_STORAGE_KEY);
      this.bumpScene();
      this.$nextTick(() => this.$refs.orbitView?.updateScene());
    },
    initWindowSync() {
      if (typeof BroadcastChannel === "undefined") return;
      this.syncChannel = new BroadcastChannel(SYNC_CHANNEL_NAME);
      this.syncChannel.onmessage = (event) => this.handleSyncMessage(event.data || {});
      this.postSyncMessage({ kind: "hello" });
      if (this.isViewerWindow) {
        setTimeout(() => this.requestPeerSnapshot(), 50);
      }
    },
    postSyncMessage(payload) {
      if (!this.syncChannel) return;
      this.syncChannel.postMessage({
        ...payload,
        sourceWindowId: this.syncWindowId,
        sourceIsViewer: this.isViewerWindow,
        sentAt: Date.now(),
      });
    },
    sharedSettingsSnapshot() {
      return {
        distanceUnit: this.distanceUnit,
        timeUnit: this.timeUnit,
        sceneDistanceUnit: this.sceneDistanceUnit,
        projection: this.state.projection,
        focusBodyIdx: this.state.focusBodyIdx,
        referenceBodyIdx: this.state.referenceBodyIdx,
        viewExtentOverride: this.state.viewExtentOverride,
        trajectoryOverrides: this.plainTrajectoryOverrides(),
        tableRefreshHz: this.state.tableRefreshHz,
        futureRefresh: this.state.futureRefresh,
        cameraState: this.cameraState ? { ...this.cameraState } : null,
        globalTrajectory: { ...this.globalTrajectorySettings() },
      };
    },
    applySharedSettings(settings, options = {}) {
      if (!settings || typeof settings !== "object") return;
      this.applyingRemoteSync = true;
      try {
        if (DISTANCE_UNIT_KM[settings.distanceUnit] != null) this.distanceUnit = settings.distanceUnit;
        if (TIME_UNIT_SECONDS[settings.timeUnit] != null) this.timeUnit = settings.timeUnit;
        if (DISTANCE_UNIT_KM[settings.sceneDistanceUnit] != null) this.sceneDistanceUnit = settings.sceneDistanceUnit;
        if (["xy", "xz", "yz"].includes(settings.projection)) this.state.projection = settings.projection;
        if ("focusBodyIdx" in settings) this.state.focusBodyIdx = settings.focusBodyIdx;
        if ("referenceBodyIdx" in settings) this.state.referenceBodyIdx = settings.referenceBodyIdx;
        if ("viewExtentOverride" in settings) this.state.viewExtentOverride = settings.viewExtentOverride;
        if (settings.globalTrajectory) {
          const global = settings.globalTrajectory;
          this.state.futureHorizon = clamp(Math.round(Number(global.futureHorizon) || 0), 0, FUTURE_HORIZON_MAX);
          this.state.futureSamples = clamp(Math.round(Number(global.futureSamples) || this.state.futureSamples), 16, FUTURE_SAMPLES_MAX);
          this.state.futureSmooth = global.futureSmooth !== false;
          this.state.maxTrail = clamp(Math.round(Number(global.maxTrail) || this.state.maxTrail), 1, 20000);
          this.state.trailSampleInterval = clamp(Number(global.trailSampleInterval) || 0, 0, FUTURE_HORIZON_MAX);
          this.state.historyCompactEnabled = global.historyCompactEnabled !== false;
          this.state.historyNearAge = Math.max(0, Number(global.historyNearAge) || 0);
          this.state.historyMidAge = Math.max(0, Number(global.historyMidAge) || 0);
          this.state.historyMidInterval = Math.max(0, Number(global.historyMidInterval) || 0);
          this.state.historyFarInterval = Math.max(0, Number(global.historyFarInterval) || 0);
        }
        if (settings.trajectoryOverrides && typeof settings.trajectoryOverrides === "object") {
          const next = {};
          for (const [idx, value] of Object.entries(settings.trajectoryOverrides)) next[idx] = { ...value };
          this.state.trajectoryOverrides = next;
        }
        if (settings.tableRefreshHz != null) {
          this.state.tableRefreshHz = clamp(Number(settings.tableRefreshHz) || TABLE_REFRESH_HZ_DEFAULT, 0.2, 60);
        }
        if (settings.futureRefresh != null) {
          this.state.futureRefresh = clamp(Math.round(Number(settings.futureRefresh) || this.state.futureRefresh), FUTURE_REFRESH_MIN, FUTURE_HORIZON_MAX);
        }
        if (settings.cameraState) this.cameraState = { ...settings.cameraState };
        this.previousDistanceUnit = this.distanceUnit;
        this.previousTimeUnit = this.timeUnit;
        this.loadTrajectoryDraftFromGlobal();
        this.syncWorkerSettings(options.forceWorker !== false && this.state.bodies.length > 0);
        if (["xy", "xz", "yz"].includes(settings.projection) && !settings.cameraState) {
          this.$nextTick(() => {
            const previous = this.applyingRemoteSync;
            this.applyingRemoteSync = true;
            try {
              this.$refs.orbitView?.setProjection(settings.projection);
            } finally {
              this.applyingRemoteSync = previous;
            }
          });
        }
        this.bumpScene();
      } finally {
        this.applyingRemoteSync = false;
      }
      if (options.persist) this.saveGlobalTrajectorySettings();
    },
    requestPeerSnapshot() {
      if (!this.syncChannel || this.pendingSnapshotRequestId) return;
      const requestId = `${this.syncWindowId}_${Date.now().toString(36)}`;
      this.pendingSnapshotRequestId = requestId;
      this.pendingSnapshotResponderId = null;
      this.postSyncMessage({ kind: "snapshot_request", requestId });
      this.pendingSnapshotTimer = setTimeout(() => {
        this.pendingSnapshotTimer = null;
        this.pendingSnapshotRequestId = null;
        this.pendingSnapshotResponderId = null;
      }, SNAPSHOT_RESPONSE_WAIT_MS);
    },
    handleSyncMessage(message) {
      if (!message || message.sourceWindowId === this.syncWindowId) return;
      if (message.targetWindowId && message.targetWindowId !== this.syncWindowId) return;
      if (message.kind === "snapshot_request") {
        this.handleSnapshotRequest(message);
      } else if (message.kind === "snapshot_response") {
        this.handleSnapshotResponse(message);
      } else if (message.kind === "shared_settings") {
        this.handleSharedSettings(message);
      } else if (message.kind === "camera_state") {
        this.handleRemoteCameraState(message);
      } else if (message.kind === "clear_history") {
        this.handleRemoteClearHistory(message);
      }
    },
    handleSnapshotRequest(message) {
      if (!this.streamWorker || !message.requestId) return;
      this.pendingExportRequestId = message.requestId;
      this.pendingExportTargetId = message.sourceWindowId;
      this.streamWorker.postMessage({ type: "export_state", requestId: message.requestId });
    },
    handleSnapshotResponse(message) {
      if (!this.pendingSnapshotRequestId || message.requestId !== this.pendingSnapshotRequestId) return;
      if (this.pendingSnapshotResponderId && message.sourceIsViewer) return;
      this.pendingSnapshotResponderId = message.sourceWindowId;
      if (!message.sourceIsViewer) {
        if (this.pendingSnapshotTimer != null) clearTimeout(this.pendingSnapshotTimer);
        this.pendingSnapshotTimer = null;
        this.pendingSnapshotRequestId = null;
      }
      this.applySharedSettings(message.settings, { persist: false, forceWorker: false });
      if (message.workerSnapshot) {
        this.streamWorker?.postMessage({ type: "import_state", snapshot: message.workerSnapshot });
      }
      this.rememberPeerVersion(message);
    },
    handleSharedSettings(message) {
      if (!this.shouldApplyPeerMessage(message)) return;
      this.applySharedSettings(message.settings, { persist: false });
    },
    handleRemoteCameraState(message) {
      if (!this.shouldApplyPeerMessage(message)) return;
      if (message.cameraState) this.cameraState = { ...message.cameraState };
    },
    handleRemoteClearHistory(message) {
      if (!this.shouldApplyPeerMessage(message)) return;
      this.streamWorker?.postMessage({ type: "clear_history" });
      this.bumpScene();
    },
    shouldApplyPeerMessage(message) {
      const source = message.sourceWindowId;
      const version = Number(message.syncVersion) || 0;
      if (!source || version <= 0) return false;
      const previous = Number(this.syncPeerVersions[source]) || 0;
      if (version <= previous) return false;
      this.syncPeerVersions[source] = version;
      return true;
    },
    rememberPeerVersion(message) {
      const source = message.sourceWindowId;
      const version = Number(message.syncVersion) || 0;
      if (source && version > 0) this.syncPeerVersions[source] = Math.max(Number(this.syncPeerVersions[source]) || 0, version);
    },
    broadcastSharedSettings(immediate = false) {
      if (!this.syncChannel || this.applyingRemoteSync) return;
      const post = () => {
        this.syncBroadcastTimer = null;
        this.lastBroadcastAt = Date.now();
        this.syncVersion += 1;
        this.postSyncMessage({
          kind: "shared_settings",
          syncVersion: this.syncVersion,
          settings: this.sharedSettingsSnapshot(),
        });
      };
      if (immediate || Date.now() - this.lastBroadcastAt >= SYNC_THROTTLE_MS) {
        if (this.syncBroadcastTimer != null) {
          clearTimeout(this.syncBroadcastTimer);
          this.syncBroadcastTimer = null;
        }
        post();
      } else if (this.syncBroadcastTimer == null) {
        this.syncBroadcastTimer = setTimeout(post, SYNC_THROTTLE_MS);
      }
    },
    broadcastCameraState(immediate = false) {
      if (!this.syncChannel || this.applyingRemoteSync || !this.cameraState) return;
      const post = () => {
        this.cameraBroadcastTimer = null;
        this.lastCameraBroadcastAt = Date.now();
        this.syncVersion += 1;
        this.postSyncMessage({
          kind: "camera_state",
          syncVersion: this.syncVersion,
          cameraState: { ...this.cameraState },
        });
      };
      if (immediate || Date.now() - this.lastCameraBroadcastAt >= CAMERA_SYNC_THROTTLE_MS) {
        if (this.cameraBroadcastTimer != null) {
          clearTimeout(this.cameraBroadcastTimer);
          this.cameraBroadcastTimer = null;
        }
        post();
      } else if (this.cameraBroadcastTimer == null) {
        this.cameraBroadcastTimer = setTimeout(post, CAMERA_SYNC_THROTTLE_MS);
      }
    },
    handleViewerCameraChange(next) {
      if (!next || this.applyingRemoteSync) return;
      this.cameraState = { ...next };
      this.broadcastCameraState(false);
    },
    plainTrajectoryOverrides() {
      const out = {};
      for (const [idx, settings] of Object.entries(this.state.trajectoryOverrides || {})) {
        out[idx] = { ...settings };
      }
      return out;
    },
    plainDisplayFrameOverrides() {
      const out = {};
      for (const [idx, settings] of Object.entries(this.state.displayFrameOverrides || {})) {
        out[idx] = { ...settings };
      }
      return out;
    },
    workerConfig() {
      return {
        defaultTrajectory: { ...this.globalTrajectorySettings() },
        bodyTrajectory: this.plainTrajectoryOverrides(),
        focusBodyIdx: this.state.focusBodyIdx,
        referenceBodyIdx: this.state.referenceBodyIdx,
        displayFrameOverrides: this.plainDisplayFrameOverrides(),
        viewExtentOverride: this.state.viewExtentOverride,
        tableIntervalMs: 1000 / Math.max(0.2, Number(this.state.tableRefreshHz) || TABLE_REFRESH_HZ_DEFAULT),
        viewerIntervalMs: VIEWER_UPDATE_INTERVAL_MS,
      };
    },
    syncWorkerSettings(force = false) {
      if (!this.streamWorker) return;
      this.streamWorker.postMessage({ type: "configure", config: this.workerConfig() });
      if (force) {
        this.streamWorker.postMessage({ type: "request_table" });
        this.streamWorker.postMessage({ type: "request_viewer" });
      }
    },
    storedValue(key, fallback, table) {
      const value = localStorage.getItem(key);
      return table[value] != null ? value : fallback;
    },
    storedNumber(key, fallback) {
      const value = Number(localStorage.getItem(key));
      return Number.isFinite(value) ? value : fallback;
    },
    globalTrajectorySettings() {
      return {
        futureHorizon: this.state.futureHorizon,
        futureSamples: this.state.futureSamples,
        futureSmooth: this.state.futureSmooth,
        maxTrail: this.state.maxTrail,
        trailSampleInterval: this.state.trailSampleInterval,
        historyCompactEnabled: this.state.historyCompactEnabled,
        historyNearAge: this.state.historyNearAge,
        historyMidAge: this.state.historyMidAge,
        historyMidInterval: this.state.historyMidInterval,
        historyFarInterval: this.state.historyFarInterval,
      };
    },
    displayTrajectorySettings(raw) {
      return {
        futureHorizon: Number(this.unitInputText(this.rawTimeToDisplay(raw.futureHorizon))),
        futureSamples: Number(raw.futureSamples) || 720,
        futureSamplingMode: "manual",
        futurePeriodCycles: 1,
        futurePeriodPoints: 500,
        futureRefresh: Number(this.unitInputText(this.rawTimeToDisplay(this.state.futureRefresh))),
        futureSmooth: raw.futureSmooth !== false,
        maxTrail: Number(raw.maxTrail) || 300,
        trailSampleInterval: Number(this.unitInputText(this.rawTimeToDisplay(raw.trailSampleInterval))),
        historySamplingMode: "manual",
        historyPeriodPoints: 500,
        historyNearAge: Number(this.unitInputText(this.rawTimeToDisplay(raw.historyNearAge))),
        historyMidAge: Number(this.unitInputText(this.rawTimeToDisplay(raw.historyMidAge))),
        historyMidInterval: Number(this.unitInputText(this.rawTimeToDisplay(raw.historyMidInterval))),
        historyFarInterval: Number(this.unitInputText(this.rawTimeToDisplay(raw.historyFarInterval))),
        historyCompactEnabled: raw.historyCompactEnabled !== false,
        tableRefreshHz: Number(this.state.tableRefreshHz) || TABLE_REFRESH_HZ_DEFAULT,
      };
    },
    rawTrajectoryDraft() {
      return {
        futureHorizon: clamp(Math.round(Number(this.displayTimeToRaw(this.trajectoryDraft.futureHorizon)) || 0), 0, FUTURE_HORIZON_MAX),
        futureSamples: clamp(Math.round(Number(this.trajectoryDraft.futureSamples) || this.state.futureSamples), 16, FUTURE_SAMPLES_MAX),
        futureSmooth: Boolean(this.trajectoryDraft.futureSmooth),
        maxTrail: clamp(Math.round(Number(this.trajectoryDraft.maxTrail) || this.state.maxTrail), 1, 20000),
        trailSampleInterval: clamp(Number(this.displayTimeToRaw(this.trajectoryDraft.trailSampleInterval)) || 0, 0, FUTURE_HORIZON_MAX),
        historyCompactEnabled: Boolean(this.trajectoryDraft.historyCompactEnabled),
        historyNearAge: Math.max(0, Number(this.displayTimeToRaw(this.trajectoryDraft.historyNearAge)) || 0),
        historyMidAge: Math.max(0, Number(this.displayTimeToRaw(this.trajectoryDraft.historyMidAge)) || 0),
        historyMidInterval: Math.max(0, Number(this.displayTimeToRaw(this.trajectoryDraft.historyMidInterval)) || 0),
        historyFarInterval: Math.max(0, Number(this.displayTimeToRaw(this.trajectoryDraft.historyFarInterval)) || 0),
      };
    },
    orbitPeriodSeconds(idx) {
      const orbit = this.state.bodyOrbit[idx] || this.state.bodyOrbit[String(idx)] || {};
      const period = Number(orbit.P);
      return Number.isFinite(period) && period > 0 ? period : 0;
    },
    normalizedFuturePeriodCycles() {
      return Math.max(0.01, Number(this.trajectoryDraft.futurePeriodCycles) || 1);
    },
    normalizedFuturePeriodPoints() {
      return clamp(Math.round(Number(this.trajectoryDraft.futurePeriodPoints) || 500), 1, FUTURE_SAMPLES_MAX);
    },
    normalizedHistoryPeriodPoints() {
      return clamp(Math.round(Number(this.trajectoryDraft.historyPeriodPoints) || 500), 1, 20000);
    },
    futureHorizonFromPeriod(period, cycles = this.normalizedFuturePeriodCycles()) {
      return clamp(Math.round(Number(period) * cycles || 0), 0, FUTURE_HORIZON_MAX);
    },
    futureSamplesFromPeriod(cycles = this.normalizedFuturePeriodCycles(), points = this.normalizedFuturePeriodPoints()) {
      return clamp(Math.round(cycles * points + 1), 16, FUTURE_SAMPLES_MAX);
    },
    trailIntervalFromPeriod(period, points = this.normalizedHistoryPeriodPoints()) {
      return clamp(Number(period) / Math.max(1, points) || 0, 0, FUTURE_HORIZON_MAX);
    },
    formatDisplayTimeRange(values) {
      const finite = values.filter((value) => Number.isFinite(Number(value)));
      if (!finite.length) return "--";
      const minValue = Math.min(...finite);
      const maxValue = Math.max(...finite);
      const format = (value) => `${this.unitInputText(this.rawTimeToDisplay(value))}${this.timeUnit}`;
      if (Math.abs(maxValue - minValue) <= Math.max(1, Math.abs(maxValue)) * 1.0e-9) return format(minValue);
      return `${format(minValue)}-${format(maxValue)}`;
    },
    trajectorySettingsForSelectedBody(idx, draftSettings) {
      const settings = { ...draftSettings };
      const current = this.state.trajectoryOverrides[idx] || this.state.trajectoryOverrides[String(idx)] || this.globalTrajectorySettings();
      const period = this.orbitPeriodSeconds(idx);
      if (period > 0 && this.trajectoryDraft.futureSamplingMode === "period") {
        settings.futureHorizon = this.futureHorizonFromPeriod(period);
        settings.futureSamples = this.futureSamplesFromPeriod();
      } else if (this.trajectoryDraft.futureSamplingMode === "period") {
        settings.futureHorizon = current.futureHorizon;
        settings.futureSamples = current.futureSamples;
      }
      if (period > 0 && this.trajectoryDraft.historySamplingMode === "period") {
        settings.trailSampleInterval = this.trailIntervalFromPeriod(period);
      } else if (this.trajectoryDraft.historySamplingMode === "period") {
        settings.trailSampleInterval = current.trailSampleInterval;
      }
      return settings;
    },
    loadTrajectoryDraftFromGlobal() {
      this.trajectoryDraft = this.displayTrajectorySettings(this.globalTrajectorySettings());
    },
    loadTrajectoryDraftFromSelected() {
      const selected = this.trajectorySelectedIndexes();
      if (selected.length !== 1) return;
      const settings = this.state.trajectoryOverrides[selected[0]] || this.globalTrajectorySettings();
      this.trajectoryDraft = this.displayTrajectorySettings(settings);
    },
    trajectorySelectedIndexes() {
      return Object.entries(this.state.trajectorySelection)
        .filter(([, selected]) => Boolean(selected))
        .map(([idx]) => Number(idx))
        .filter((idx) => Number.isFinite(idx));
    },
    isTrajectorySelected(idx) {
      return Boolean(this.state.trajectorySelection[idx]);
    },
    hasTrajectoryOverride(idx) {
      return Boolean(this.state.trajectoryOverrides[idx]);
    },
    toggleTrajectorySelection(idx, selected) {
      if (selected) this.state.trajectorySelection[idx] = true;
      else delete this.state.trajectorySelection[idx];
      if (!this.trajectorySelectedCount) this.resetTrajectoryPeriodModes();
    },
    selectAllTrajectoryBodies() {
      const next = {};
      for (const body of this.state.bodies) next[body.idx] = true;
      this.state.trajectorySelection = next;
    },
    clearTrajectorySelection() {
      this.state.trajectorySelection = {};
      this.resetTrajectoryPeriodModes();
    },
    resetTrajectoryPeriodModes() {
      this.trajectoryDraft.futureSamplingMode = "manual";
      this.trajectoryDraft.historySamplingMode = "manual";
    },
    resetSelectedTrajectoryOverrides() {
      const selected = this.trajectorySelectedIndexes();
      if (!selected.length) return;
      const overrides = { ...this.state.trajectoryOverrides };
      for (const idx of selected) delete overrides[idx];
      this.state.trajectoryOverrides = overrides;
      this.syncWorkerSettings(true);
      this.sendFutureSettingsCommand();
      this.compactHistoryNow(true);
      this.bumpScene();
      this.broadcastSharedSettings(true);
    },
    applyTrajectoryDraft() {
      const settings = this.rawTrajectoryDraft();
      const selected = this.trajectorySelectedIndexes();
      const tableHz = clamp(Number(this.trajectoryDraft.tableRefreshHz) || TABLE_REFRESH_HZ_DEFAULT, 0.2, 60);
      const futureRefresh = clamp(Math.round(Number(this.displayTimeToRaw(this.trajectoryDraft.futureRefresh)) || this.state.futureRefresh), FUTURE_REFRESH_MIN, FUTURE_HORIZON_MAX);
      this.state.tableRefreshHz = tableHz;
      this.state.futureRefresh = futureRefresh;
      localStorage.setItem("cde2.tableRefreshHz", String(tableHz));
      localStorage.setItem("cde2.futureRefresh", String(futureRefresh));

      if (selected.length > 0) {
        const overrides = { ...this.state.trajectoryOverrides };
        for (const idx of selected) overrides[idx] = this.trajectorySettingsForSelectedBody(idx, settings);
        this.state.trajectoryOverrides = overrides;
      } else {
        this.state.futureHorizon = settings.futureHorizon;
        this.state.futureSamples = settings.futureSamples;
        this.state.futureSmooth = settings.futureSmooth;
        this.state.maxTrail = settings.maxTrail;
        this.state.trailSampleInterval = settings.trailSampleInterval;
        this.state.historyCompactEnabled = settings.historyCompactEnabled;
        this.state.historyNearAge = settings.historyNearAge;
        this.state.historyMidAge = settings.historyMidAge;
        this.state.historyMidInterval = settings.historyMidInterval;
        this.state.historyFarInterval = settings.historyFarInterval;
        this.saveGlobalTrajectorySettings();
      }

      this.syncWorkerSettings(true);
      this.sendFutureSettingsCommand();
      this.compactHistoryNow(true);
      this.bumpScene();
      this.broadcastSharedSettings(true);
    },
    saveGlobalTrajectorySettings() {
      localStorage.setItem("cde2.futureHorizon", String(this.state.futureHorizon));
      localStorage.setItem("cde2.futureSamples", String(this.state.futureSamples));
      localStorage.setItem("cde2.futureRefresh", String(this.state.futureRefresh));
      localStorage.setItem("cde2.futureSmooth", this.state.futureSmooth ? "1" : "0");
      localStorage.setItem("cde2.trailLength", String(this.state.maxTrail));
      localStorage.setItem("cde2.trailSampleInterval", String(this.state.trailSampleInterval));
      localStorage.setItem("cde2.historyCompactEnabled", this.state.historyCompactEnabled ? "1" : "0");
      localStorage.setItem("cde2.historyNearAge", String(this.state.historyNearAge));
      localStorage.setItem("cde2.historyMidAge", String(this.state.historyMidAge));
      localStorage.setItem("cde2.historyMidInterval", String(this.state.historyMidInterval));
      localStorage.setItem("cde2.historyFarInterval", String(this.state.historyFarInterval));
    },
    initEnergyChart() {
      this.energyChart = new Chart(this.$refs.energyCanvas, {
        type: "line",
        data: { datasets: [{ label: "Energy", data: [], borderColor: "#58a6ff", pointRadius: 0, borderWidth: 1 }] },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          plugins: { legend: { display: false } },
          scales: {
            x: { type: "linear", grid: { color: "#30363d" }, ticks: { color: "#8b949e", font: { size: 10 } } },
            y: { grid: { color: "#30363d" }, ticks: { color: "#8b949e", font: { size: 10 } } },
          },
        },
      });
    },
    connect() {
      const ws = new WebSocket(`ws://${location.host}/ws`);
      ws.binaryType = "arraybuffer";
      ws.onopen = () => {
        this.wsStatus = "connected";
        if (!this.isViewerWindow) this.sendFutureSettingsCommand();
      };
      ws.onclose = () => {
        this.wsStatus = "disconnected";
        setTimeout(() => this.connect(), 2000);
      };
      ws.onmessage = (event) => {
        if (!this.streamWorker) return;
        if (event.data instanceof ArrayBuffer) {
          this.streamWorker.postMessage({ type: "ingest_binary", buffer: event.data }, [event.data]);
        } else {
          this.streamWorker.postMessage({ type: "ingest", text: event.data });
        }
      };
      this.state.ws = ws;
    },
    handleWorkerMessage(msg) {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "viewer_frame") {
        this.viewerFrame = msg.frame;
        this.updateRuntimeSeekPreviewFromFrame(msg.frame);
        this.sceneVersion += 1;
      } else if (msg.type === "table_frame") {
        const previousFocus = this.state.focusBodyIdx;
        const previousReference = this.state.referenceBodyIdx;
        this.state.streamInfo = msg.streamInfo && typeof msg.streamInfo === "object" ? msg.streamInfo : {};
        this.applySceneUnitFromStream(this.state.streamInfo || msg);
        if (msg.runtimeTiming && typeof msg.runtimeTiming === "object") this.applyRuntimeTimingStatus(msg.runtimeTiming, { syncDraft: false });
        this.state.bodies = msg.bodies || [];
        this.state.bodyState = msg.bodyState || {};
        this.state.bodyOrbit = msg.bodyOrbit || {};
        this.state.displayBodyState = msg.displayBodyState || this.state.bodyState;
        this.state.displayBodyOrbit = msg.displayBodyOrbit || this.state.bodyOrbit;
        this.state.displayFrames = msg.displayFrames || {};
        this.state.simTime = msg.simTime;
        this.state.G = msg.G || this.state.G;
        this.state.totalHistoryPoints = msg.totalHistoryPoints || 0;
        this.state.futureAvailableHorizon = msg.futureAvailableHorizon || 0;
        this.state.futureDt = msg.futureDt || 0;
        this.state.futureSourceTime = msg.futureSourceTime || this.state.simTime;
        const live = new Set(this.state.bodies.map((body) => String(body.idx)));
        for (const key of Object.keys(this.state.trajectorySelection)) if (!live.has(String(key))) delete this.state.trajectorySelection[key];
        for (const key of Object.keys(this.state.trajectoryOverrides)) if (!live.has(String(key))) delete this.state.trajectoryOverrides[key];
        for (const key of Object.keys(this.state.displayFrameOverrides)) if (!live.has(String(key))) delete this.state.displayFrameOverrides[key];
        if (Array.isArray(msg.energyHistory) && msg.energyHistory.length !== this.lastEnergyCount) {
          this.state.energyHistory = msg.energyHistory;
          this.lastEnergyCount = msg.energyHistory.length;
          this.updateEnergyChart();
        }
        if (!this.state.bodies.some((body) => this.sameBodyIndex(body.idx, previousFocus))) this.state.focusBodyIdx = null;
        if (!this.state.bodies.some((body) => this.sameBodyIndex(body.idx, previousReference))) this.state.referenceBodyIdx = null;
        this.ensureManeuverTarget();
      } else if (msg.type === "event") {
        if (msg.event?.type === "runtime_timing") this.applyRuntimeTimingStatus(msg.event);
        if (msg.event?.type === "runtime_seek") this.applyRuntimeSeekStatus(msg.event);
        this.state.events.push(msg.event);
        this.handleManeuverEvent(msg.event);
        this.$nextTick(() => {
          if (this.$refs.eventLog) this.$refs.eventLog.scrollTop = this.$refs.eventLog.scrollHeight;
        });
      } else if (msg.type === "parse_error") {
        this.state.events.push({ type: "command_ack", ok: false, command: "parse", error: msg.error });
      } else if (msg.type === "export_state") {
        this.handleWorkerExportState(msg);
      }
    },
    handleWorkerExportState(msg) {
      if (!this.pendingExportRequestId || msg.requestId !== this.pendingExportRequestId) return;
      this.syncVersion += 1;
      this.postSyncMessage({
        kind: "snapshot_response",
        targetWindowId: this.pendingExportTargetId,
        requestId: this.pendingExportRequestId,
        syncVersion: this.syncVersion,
        settings: this.sharedSettingsSnapshot(),
        workerSnapshot: msg.snapshot,
      });
      this.pendingExportRequestId = null;
      this.pendingExportTargetId = null;
    },
    handleMessage(msg) {
      if (msg.type === "init") {
        this.applySceneUnitFromStream(msg);
        this.state.streamInfo = {
          units: msg.units,
          G: msg.G,
          position_scale: msg.position_scale,
          radius_scale: msg.radius_scale,
          time_basis: msg.time_basis && typeof msg.time_basis === "object" ? { ...msg.time_basis } : undefined,
        };
        const hadBodies = this.state.bodies.length > 0;
        const previousFocus = this.state.focusBodyIdx;
        const previousReference = this.state.referenceBodyIdx;
        const previousTrails = this.state.trails;
        const previousBodyState = this.state.bodyState;
        const previousBodyOrbit = this.state.bodyOrbit;
        const nextTrails = {};
        const nextBodyState = {};
        const nextBodyOrbit = {};
        this.state.bodies = msg.bodies || [];
        this.state.G = msg.G || 1.0;
        this.state.futureTrails = {};
        this.state.futureAvailableHorizon = 0;
        this.state.futureSourceTime = 0;
        this.state.futureDt = 0;
        if (!hadBodies) {
          this.state.energyHistory = [];
          this.state.events = [];
        }
        const nextFocus = this.state.bodies.find((b) => this.sameBodyIndex(b.idx, previousFocus));
        const nextReference = this.state.bodies.find((b) => this.sameBodyIndex(b.idx, previousReference));
        this.state.focusBodyIdx = nextFocus ? Number(nextFocus.idx) : null;
        this.state.referenceBodyIdx = nextReference ? Number(nextReference.idx) : null;
        this.state.viewExtentOverride = null;
        this.state.bodies.forEach((b) => {
          nextTrails[b.idx] = previousTrails[b.idx] || [];
          nextBodyState[b.idx] = Object.assign({
            idx: b.idx,
            id: b.id,
            display_name: b.id,
            m: b.m || 0,
            r: b.r || 0,
            tags: b.tags || {},
            group: b.group || b.tags?.group || "unknown",
          }, previousBodyState[b.idx] || {});
          if (previousBodyOrbit[b.idx]) nextBodyOrbit[b.idx] = previousBodyOrbit[b.idx];
        });
        this.state.trails = nextTrails;
        this.state.bodyState = nextBodyState;
        this.state.bodyOrbit = nextBodyOrbit;
        this.state.displayBodyState = nextBodyState;
        this.state.displayBodyOrbit = nextBodyOrbit;
        this.state.displayFrames = {};
        this.state.nextHistoryCompactT = 0;
        this.scheduleFutureSettingsCommand();
        this.bumpScene();
      } else if (msg.type === "state") {
        this.state.simTime = msg.t;
        for (const body of msg.bodies || []) {
          this.ensureBodyMetadataFromState(body);
          this.state.bodyState[body.idx] = body;
          this.state.displayBodyState[body.idx] = body;
          if (body.orbit) this.state.bodyOrbit[body.idx] = body.orbit;
          if (body.orbit) this.state.displayBodyOrbit[body.idx] = body.orbit;
          if (!this.state.trails[body.idx]) this.state.trails[body.idx] = [];
          const trailPoint = this.point3D(body);
          trailPoint.t = msg.t;
          this.appendTrailPoint(this.state.trails[body.idx], trailPoint);
        }
        this.maybeCompactHistory(msg.t);
        if (msg.energy != null) {
          this.state.energyHistory.push({ t: msg.t, energy: msg.energy });
          if (this.state.energyHistory.length > 500) this.state.energyHistory.shift();
          this.updateEnergyChart();
        }
        this.bumpScene();
      } else if (msg.type === "future_trails") {
        this.handleFutureTrails(msg);
      } else if (msg.type === "collision" || msg.type === "command_ack") {
        this.state.events.push(msg);
        this.$nextTick(() => {
          if (this.$refs.eventLog) this.$refs.eventLog.scrollTop = this.$refs.eventLog.scrollHeight;
        });
      } else if (msg.type === "runtime_timing") {
        this.applyRuntimeTimingStatus(msg);
        this.state.events.push(msg);
      } else if (msg.type === "runtime_seek") {
        this.applyRuntimeSeekStatus(msg);
        this.state.events.push(msg);
      } else if (msg.type === "end") {
        this.state.simTime = msg.t;
      }
    },
    bumpScene() {
      const now = typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
      const elapsed = now - this.lastSceneUpdateAt;
      const commit = () => {
        this.sceneUpdateTimer = null;
        this.lastSceneUpdateAt = typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
        this.sceneVersion += 1;
      };
      if (elapsed >= VIEWER_UPDATE_INTERVAL_MS) {
        if (this.sceneUpdateTimer != null) {
          clearTimeout(this.sceneUpdateTimer);
          this.sceneUpdateTimer = null;
        }
        commit();
      } else if (this.sceneUpdateTimer == null) {
        this.sceneUpdateTimer = setTimeout(commit, Math.max(1, VIEWER_UPDATE_INTERVAL_MS - elapsed));
      }
    },
    applySceneUnitFromStream(msg) {
      const sourceUnit = msg?.units?.position;
      const sourceKm = DISTANCE_UNIT_KM[sourceUnit];
      const scale = Number(msg?.position_scale == null ? 1 : msg.position_scale);
      if (!Number.isFinite(sourceKm) || !Number.isFinite(scale) || scale <= 0) return;
      const inferred = this.findDistanceUnitForKm(sourceKm / scale);
      if (inferred) this.sceneDistanceUnit = inferred;
    },
    findDistanceUnitForKm(kmPerRaw) {
      let best = null;
      let bestErr = Infinity;
      for (const [unit, target] of Object.entries(DISTANCE_UNIT_KM)) {
        const err = Math.abs(Math.log(kmPerRaw / target));
        if (err < bestErr) {
          bestErr = err;
          best = unit;
        }
      }
      return bestErr < 1.0e-8 ? best : null;
    },
    ensureBodyMetadataFromState(body) {
      if (body == null || body.idx == null) return;
      const existing = this.bodyMetaByIdx(body.idx);
      if (existing) {
        if (body.r != null) existing.r = body.r;
        if (body.tags && !existing.tags) existing.tags = body.tags;
        if (body.visual && typeof body.visual === "object") existing.visual = body.visual;
        return;
      }
      const tags = body.tags && typeof body.tags === "object" ? body.tags : {};
      const id = body.display_name || body.id || `body ${body.idx}`;
      this.state.bodies.push({
        id,
        idx: body.idx,
        m: body.m || 0,
        r: body.r || 0,
        tags,
        visual: body.visual && typeof body.visual === "object" ? body.visual : null,
        group: tags.group || this.classifyBody(body.m || 0, tags),
      });
      this.state.bodies.sort((a, b) => a.idx - b.idx);
      if (!this.state.trails[body.idx]) this.state.trails[body.idx] = [];
    },
    handleFutureTrails(msg) {
      const next = {};
      for (const trail of msg.trails || []) {
        let idx = Number(trail.idx != null ? trail.idx : (trail.source_index != null ? trail.source_index : trail.sourceIndex));
        const id = trail.id || trail.body_id || trail.bodyId;
        if (!Number.isFinite(idx) && id) {
          const matched = this.state.bodies.find((body) => this.sameBodyId(body.id, id));
          if (matched) idx = matched.idx;
        }
        if (!Number.isFinite(idx)) continue;
        const points = (trail.points || []).map(this.normalizeFuturePoint).filter(Boolean);
        next[idx] = { id: id || this.bodyName(idx), kind: trail.kind || "prediction", points };
      }
      this.state.futureTrails = next;
      this.state.futureAvailableHorizon = Number(msg.horizon) || 0;
      this.state.futureDt = Number(msg.dt) || 0;
      const sourceTime = Number(msg.t0 != null ? msg.t0 : msg.t);
      this.state.futureSourceTime = Number.isFinite(sourceTime) ? sourceTime : this.state.simTime;
      this.bumpScene();
    },
    normalizeFuturePoint(point) {
      if (Array.isArray(point)) {
        if (point.length >= 4) return { t: Number(point[0]) || 0, x: Number(point[1]) || 0, y: Number(point[2]) || 0, z: Number(point[3]) || 0 };
        if (point.length >= 3) return { t: null, x: Number(point[0]) || 0, y: Number(point[1]) || 0, z: Number(point[2]) || 0 };
        return null;
      }
      if (!point || typeof point !== "object") return null;
      const pos = point.position || point.pos;
      if (Array.isArray(pos) && pos.length >= 3) {
        return { t: Number(point.t != null ? point.t : point.time) || 0, x: Number(pos[0]) || 0, y: Number(pos[1]) || 0, z: Number(pos[2]) || 0 };
      }
      return { t: Number(point.t != null ? point.t : point.time) || 0, x: Number(point.x) || 0, y: Number(point.y) || 0, z: Number(point.z) || 0 };
    },
    updateEnergyChart() {
      if (!this.energyChart) return;
      this.energyChart.data.datasets[0].data = this.state.energyHistory.map((entry) => ({ x: this.rawTimeToDisplay(entry.t), y: entry.energy }));
      this.energyChart.update("none");
    },
    selectedTimeSeconds() { return TIME_UNIT_SECONDS[this.timeUnit] || 1; },
    sceneKmPerRawUnit() { return DISTANCE_UNIT_KM[this.sceneDistanceUnit] || 1; },
    displayKmPerUnit() { return DISTANCE_UNIT_KM[this.distanceUnit] || 1; },
    rawDistanceToDisplay(value) { return Number(value) * this.sceneKmPerRawUnit() / this.displayKmPerUnit(); },
    displayDistanceToRaw(value) { return Number(value) * this.displayKmPerUnit() / this.sceneKmPerRawUnit(); },
    rawVelocityToDisplay(value) { return this.rawDistanceToDisplay(value) * this.selectedTimeSeconds(); },
    displayVelocityToRaw(value) { return this.displayDistanceToRaw(value) / this.selectedTimeSeconds(); },
    rawAccelerationToDisplay(value) { return this.rawDistanceToDisplay(value) * this.selectedTimeSeconds() * this.selectedTimeSeconds(); },
    rawTimeToDisplay(value) { return Number(value) / this.selectedTimeSeconds(); },
    displayTimeToRaw(value) { return Number(value) * this.selectedTimeSeconds(); },
    utcGregorianAt(rawSeconds) {
      const basis = this.state.streamInfo?.time_basis;
      const epoch = basis && typeof basis === "object" ? basis.epoch_utcgregorian : "";
      const stamp = parseUtcGregorianMillis(epoch);
      const seconds = Number(rawSeconds);
      if (stamp == null || !Number.isFinite(seconds)) return "";
      return formatUtcGregorianMillis(stamp + seconds * 1000);
    },
    rawAngularMomentumToDisplay(value) {
      const distanceScale = this.sceneKmPerRawUnit() / this.displayKmPerUnit();
      return Number(value) * distanceScale * distanceScale * this.selectedTimeSeconds();
    },
    unitInputText(value) {
      if (!Number.isFinite(Number(value))) return "";
      if (Math.abs(Number(value)) < 1.0e-12) return "0";
      return String(Number(Number(value).toPrecision(8)));
    },
    changeDistanceUnit(unit) {
      const oldDistance = this.distanceUnit;
      const oldTime = this.timeUnit;
      this.distanceUnit = unit;
      localStorage.setItem("cde2.distanceUnit", unit);
      this.convertSpawnInputsForUnitChange(oldDistance, oldTime, this.distanceUnit, this.timeUnit);
      this.loadTrajectoryDraftFromGlobal();
      this.previousDistanceUnit = this.distanceUnit;
      this.previousTimeUnit = this.timeUnit;
      this.bumpScene();
      this.updateEnergyChart();
      this.broadcastSharedSettings(true);
    },
    changeTimeUnit(unit) {
      const oldDistance = this.distanceUnit;
      const oldTime = this.timeUnit;
      this.timeUnit = unit;
      localStorage.setItem("cde2.timeUnit", unit);
      this.convertSpawnInputsForUnitChange(oldDistance, oldTime, this.distanceUnit, this.timeUnit);
      this.loadTrajectoryDraftFromGlobal();
      this.previousDistanceUnit = this.distanceUnit;
      this.previousTimeUnit = this.timeUnit;
      this.bumpScene();
      this.updateEnergyChart();
      this.broadcastSharedSettings(true);
    },
    convertSpawnInputsForUnitChange(oldDistance, oldTime, nextDistance, nextTime) {
      const distanceFactor = (DISTANCE_UNIT_KM[oldDistance] || 1) / (DISTANCE_UNIT_KM[nextDistance] || DISTANCE_UNIT_KM[oldDistance] || 1);
      const timeFactor = (TIME_UNIT_SECONDS[oldTime] || 1) / (TIME_UNIT_SECONDS[nextTime] || TIME_UNIT_SECONDS[oldTime] || 1);
      const velocityFactor = distanceFactor / timeFactor;
      ["radius", "a", "x", "y", "z"].forEach((key) => { this.spawn[key] = this.scaleNumber(this.spawn[key], distanceFactor); });
      if (this.spawn.visual?.dimensions) {
        for (const key of Object.keys(this.spawn.visual.dimensions)) {
          this.spawn.visual.dimensions[key] = this.scaleNumber(this.spawn.visual.dimensions[key], distanceFactor);
        }
      }
      if (this.visualEditor.open && this.visualEditor.draft?.dimensions) {
        for (const key of Object.keys(this.visualEditor.draft.dimensions)) {
          this.visualEditor.draft.dimensions[key] = this.scaleNumber(this.visualEditor.draft.dimensions[key], distanceFactor);
        }
      }
      this.spawn.time = this.scaleNumber(this.spawn.time, timeFactor);
      ["vx", "vy", "vz"].forEach((key) => { this.spawn[key] = this.scaleNumber(this.spawn[key], velocityFactor); });
    },
    scaleNumber(value, factor) {
      const parsed = Number(value);
      if (!Number.isFinite(parsed) || !Number.isFinite(factor) || factor <= 0) return value;
      return Number(this.unitInputText(parsed * factor));
    },
    fmt(value, digits = 4) {
      const number = Number(value);
      if (value == null || Number.isNaN(number)) return "--";
      if (Math.abs(number) < 1e-15) return "0";
      if (Math.abs(number) >= 1e4 || (Math.abs(number) < 1e-2 && number !== 0)) return number.toExponential(digits);
      return number.toFixed(digits);
    },
    fmtDistance(v, digits = 4) { return this.fmt(this.rawDistanceToDisplay(v), digits); },
    fmtVelocity(v, digits = 4) { return this.fmt(this.rawVelocityToDisplay(v), digits); },
    fmtAcceleration(v, digits = 4) { return this.fmt(this.rawAccelerationToDisplay(v), digits); },
    fmtTime(v, digits = 4) { return this.fmt(this.rawTimeToDisplay(v), digits); },
    fmtAngle(v, digits = 4) { return this.fmt(Number(v) * 180 / Math.PI, digits); },
    fmtAngularMomentum(v, digits = 4) { return this.fmt(this.rawAngularMomentumToDisplay(v), digits); },
    unitSuffix(kind) {
      if (kind === "distance") return this.distanceUnit;
      if (kind === "velocity") return `${this.distanceUnit}/${this.timeUnit}`;
      if (kind === "acceleration") return `${this.distanceUnit}/${this.timeUnit}^2`;
      if (kind === "time") return this.timeUnit;
      if (kind === "angle") return "deg";
      if (kind === "angularMomentum") return `${this.distanceUnit}^2/${this.timeUnit}`;
      return "";
    },
    columnLabel(col) {
      return col.unit ? `${col.label} ${this.unitSuffix(col.unit)}` : col.label;
    },
    formatColumn(col, meta) {
      const stateBody = this.tableBodyState(meta.idx);
      const orbit = this.tableBodyOrbit(meta.idx);
      let value;
      if (col.key === "h_orb") value = orbit.h;
      else if (col.key === "r_peri") value = orbit.r_peri;
      else if (col.key === "r_apo") value = orbit.r_apo;
      else if (Object.prototype.hasOwnProperty.call(orbit, col.key)) value = orbit[col.key];
      else value = stateBody[col.key];
      return col.fmt(value, meta);
    },
    bodyState(idx) { return this.state.bodyState[idx] || {}; },
    tableBodyState(idx) { return this.state.displayBodyState[idx] || this.state.displayBodyState[String(idx)] || this.bodyState(idx); },
    tableBodyOrbit(idx) { return this.state.displayBodyOrbit[idx] || this.state.displayBodyOrbit[String(idx)] || this.state.bodyOrbit[idx] || this.state.bodyOrbit[String(idx)] || {}; },
    point3D(body) { return { x: body?.x || 0, y: body?.y || 0, z: body?.z || 0 }; },
    isManeuverTarget(meta) {
      if (!meta) return false;
      const tags = meta.tags && typeof meta.tags === "object" ? meta.tags : {};
      return MANEUVER_GROUPS.has(this.bodyGroup(meta)) && tags.dynamic === true && tags.rail_overlay === true;
    },
    ensureManeuverTarget() {
      if (this.selectedManeuverTarget) return;
      const focused = this.maneuverTargets.find((body) => this.sameBodyIndex(body.idx, this.state.focusBodyIdx));
      const fallback = focused || this.maneuverTargets[0] || null;
      this.maneuver.targetIdx = fallback ? fallback.idx : null;
    },
    useFocusForManeuver() {
      const focused = this.maneuverTargets.find((body) => this.sameBodyIndex(body.idx, this.state.focusBodyIdx));
      if (focused) {
        this.maneuver.targetIdx = focused.idx;
        this.maneuver.error = "";
      } else {
        this.maneuver.error = "focused body is not a dynamic overlay";
      }
    },
    maneuverCommandPayload(command) {
      const target = this.selectedManeuverTarget;
      if (!target) throw new Error("select a dynamic overlay target first");
      const duration = this.displayTimeToRaw(this.maneuver.duration);
      const direction = [Number(this.maneuver.direction.x), Number(this.maneuver.direction.y), Number(this.maneuver.direction.z)];
      const mag = Math.sqrt(direction.reduce((sum, value) => sum + value * value, 0));
      if (!Number.isFinite(duration) || duration <= 0) throw new Error("duration must be positive");
      if (!Number.isFinite(Number(this.maneuver.thrust)) || Number(this.maneuver.thrust) <= 0) throw new Error("thrust must be positive");
      if (!Number.isFinite(Number(this.maneuver.isp)) || Number(this.maneuver.isp) <= 0) throw new Error("Isp must be positive");
      if (!Number.isFinite(Number(this.maneuver.dryMass)) || Number(this.maneuver.dryMass) <= 0) throw new Error("dry mass must be positive");
      if (!Number.isFinite(Number(this.maneuver.fuelMass)) || Number(this.maneuver.fuelMass) < 0) throw new Error("fuel mass must be non-negative");
      if (!Number.isFinite(mag) || mag <= 0) throw new Error("direction must be non-zero");
      return {
        type: "command",
        target: "streamer",
        command,
        idx: target.idx,
        source_index: target.idx,
        body_id: target.id,
        duration_s: duration,
        thrust_n: Number(this.maneuver.thrust),
        isp_s: Number(this.maneuver.isp),
        dry_mass_kg: Number(this.maneuver.dryMass),
        fuel_mass_kg: Number(this.maneuver.fuelMass),
        direction,
        axes: this.maneuver.axes || "VNB",
        central_body: this.maneuver.centralBody || "Earth",
        samples: clamp(Math.round(Number(this.maneuver.samples) || 64), 2, 4096),
      };
    },
    sendManeuverCommand(command) {
      if (!this.state.ws || this.state.ws.readyState !== WebSocket.OPEN) {
        this.maneuver.status = "error";
        this.maneuver.error = "websocket is not connected";
        return;
      }
      let payload;
      try {
        payload = this.maneuverCommandPayload(command);
      } catch (err) {
        this.maneuver.status = "error";
        this.maneuver.error = err.message || String(err);
        return;
      }
      this.maneuver.status = "pending";
      this.maneuver.pendingCommand = command;
      this.maneuver.error = "";
      this.state.ws.send(JSON.stringify(payload));
    },
    sendManeuverPreview() {
      this.sendManeuverCommand("plan_finite_burn");
    },
    sendManeuverCommit() {
      this.sendManeuverCommand("commit_finite_burn");
    },
    handleManeuverEvent(event) {
      if (!event) return;
      if (event.type === "command_ack" && this.maneuver.status === "pending" && event.command === this.maneuver.pendingCommand && event.ok === false) {
        this.maneuver.pendingCommand = "";
        this.maneuver.status = "error";
        this.maneuver.error = event.error || "command was not accepted";
        return;
      }
      if (!["maneuver_plan", "maneuver_commit", "maneuver_complete"].includes(event.type)) return;
      this.maneuver.lastResult = event;
      this.maneuver.pendingCommand = "";
      if (event.ok === false) {
        this.maneuver.status = "error";
        this.maneuver.error = event.error || "maneuver failed";
      } else if (event.type === "maneuver_commit") {
        this.maneuver.status = "active";
        this.maneuver.error = "";
        this.syncManeuverMassFromEvent(event);
      } else if (event.type === "maneuver_complete") {
        this.maneuver.status = "complete";
        this.maneuver.error = "";
        this.syncManeuverMassFromEvent(event);
      } else {
        this.maneuver.status = "ready";
        this.maneuver.error = "";
      }
    },
    syncManeuverMassFromEvent(event) {
      const remaining = Number(event.remaining_fuel_kg);
      if (Number.isFinite(remaining)) this.maneuver.fuelMass = Math.max(0, remaining);
      const finalMass = Number(event.final_state?.mass_kg);
      if (Number.isFinite(finalMass) && Number.isFinite(this.maneuver.fuelMass)) {
        this.maneuver.dryMass = Math.max(1, finalMass - this.maneuver.fuelMass);
      }
    },
    visualDimensionFields(geometry) {
      return VISUAL_DIMENSION_FIELDS[geometry] || VISUAL_DIMENSION_FIELDS.sphere;
    },
    defaultVisual(radius = 0.02) {
      const r = Math.max(Number(radius) || 0.02, 1.0e-9);
      return {
        geometry: "sphere",
        dimensions: {
          radius: r,
          width: r * 2,
          height: r * 4,
          depth: r * 2,
          thickness: r * 0.2,
        },
        orientation: { mode: "velocity", forward_axis: "auto", yaw: 0, pitch: 0, roll: 0 },
      };
    },
    defaultForwardAxis(geometry) {
      return geometry === "cone" ? "-z" : "+z";
    },
    normalizeForwardAxis(axis, geometry) {
      const value = String(axis || "").toLowerCase();
      if (value === "auto") return this.defaultForwardAxis(geometry);
      return VISUAL_FORWARD_AXES.some((item) => item.value === value) ? value : this.defaultForwardAxis(geometry);
    },
    cloneVisual(visual, fallbackRadius = 0.02) {
      const defaults = this.defaultVisual(fallbackRadius);
      const source = visual && typeof visual === "object" ? visual : {};
      const dimensions = Object.assign({}, defaults.dimensions, source.dimensions || {});
      const orientation = Object.assign({}, defaults.orientation, source.orientation || {});
      const geometry = VISUAL_DIMENSION_FIELDS[source.geometry] ? source.geometry : defaults.geometry;
      return {
        geometry,
        dimensions,
        orientation: {
          mode: VISUAL_ORIENTATION_MODES.some((item) => item.value === orientation.mode) ? orientation.mode : defaults.orientation.mode,
          forward_axis: this.normalizeForwardAxis(orientation.forward_axis || orientation.forwardAxis, geometry),
          yaw: Number(orientation.yaw) || 0,
          pitch: Number(orientation.pitch) || 0,
          roll: Number(orientation.roll) || 0,
        },
      };
    },
    visualDisplayToRaw(visual) {
      const draft = this.cloneVisual(visual, this.spawn.radius || 0.02);
      const out = {
        geometry: draft.geometry,
        dimensions: {},
        orientation: { ...draft.orientation },
      };
      for (const key of this.visualDimensionFields(draft.geometry)) {
        out.dimensions[key] = Math.max(0, this.displayDistanceToRaw(draft.dimensions[key]));
      }
      return out;
    },
    visualRawToDisplay(visual, fallbackRawRadius = 0.02) {
      const draft = this.cloneVisual(visual, fallbackRawRadius);
      for (const key of Object.keys(draft.dimensions)) {
        draft.dimensions[key] = this.rawDistanceToDisplay(draft.dimensions[key]);
      }
      return draft;
    },
    visualForMeta(meta) {
      const stateBody = meta ? this.bodyState(meta.idx) : {};
      const rawRadius = Number(stateBody?.r != null ? stateBody.r : meta?.r) || 0.02;
      return this.visualRawToDisplay(stateBody?.visual || meta?.visual, rawRadius);
    },
    visualLabel(meta) {
      const visual = meta?.visual || this.bodyState(meta?.idx)?.visual;
      return visual?.geometry || "sphere";
    },
    sameBodyIndex(a, b) {
      if (a == null || b == null || a === "" || b === "") return false;
      const aa = Number(a);
      const bb = Number(b);
      return Number.isFinite(aa) && Number.isFinite(bb) && aa === bb;
    },
    normalizeBodyId(value) { return String(value || "").toLowerCase().replace(/\s+/g, "_"); },
    sameBodyId(a, b) {
      const aa = this.normalizeBodyId(a);
      const bb = this.normalizeBodyId(b);
      return aa !== "" && bb !== "" && aa === bb;
    },
    bodyMetaByIdx(idx) { return this.state.bodies.find((body) => this.sameBodyIndex(body.idx, idx)) || null; },
    bodyName(idx) {
      const found = this.bodyMetaByIdx(idx);
      return found ? found.id : `body ${idx}`;
    },
    displayFrame(idx) {
      return this.state.displayFrames[idx] || this.state.displayFrames[String(idx)] || null;
    },
    displayFrameBadge(idx) {
      const frame = this.displayFrame(idx);
      if (!frame) return "";
      if (frame.mode === "inertial" || frame.refIdx == null) return "INERTIAL";
      const name = frame.refName || this.bodyName(frame.refIdx);
      return frame.mode === "auto" ? `AUTO ${name}` : `FRAME ${name}`;
    },
    displayFrameTitle(idx) {
      const frame = this.displayFrame(idx);
      if (!frame) return "";
      if (frame.mode === "inertial" || frame.refIdx == null) return "display frame: inertial";
      return `display frame: ${frame.refName || this.bodyName(frame.refIdx)} (${frame.source || frame.mode})`;
    },
    classifyBody(mass, tags) {
      if (tags?.group) return tags.group;
      if (mass <= 0) return "probe";
      if (mass >= 1e28) return "star";
      if (mass >= 1e22) return "planet";
      if (mass >= 1e18) return "moon";
      return "debris";
    },
    bodyGroup(meta) {
      const stateBody = this.bodyState(meta.idx);
      const mass = stateBody.m != null ? stateBody.m : (meta.m || 0);
      return meta.group || meta.tags?.group || this.classifyBody(mass, meta.tags);
    },
    groupColor(group) { return GROUP_COLORS[group] || GROUP_COLORS.unknown; },
    sortedMembers(members) {
      if (!this.state.sortCol) return members.slice();
      return members.slice().sort((a, b) => {
        const av = this.sortValue(a, this.state.sortCol);
        const bv = this.sortValue(b, this.state.sortCol);
        if (av < bv) return this.state.sortAsc ? -1 : 1;
        if (av > bv) return this.state.sortAsc ? 1 : -1;
        return 0;
      });
    },
    sortValue(meta, key) {
      if (key === "name") return meta.id || "";
      const stateBody = this.tableBodyState(meta.idx);
      const orbit = this.tableBodyOrbit(meta.idx);
      if (key === "h_orb") return Number(orbit.h) || 0;
      if (key === "r_peri") return Number(orbit.r_peri) || 0;
      if (key === "r_apo") return Number(orbit.r_apo) || 0;
      if (Object.prototype.hasOwnProperty.call(orbit, key)) return Number(orbit[key]) || 0;
      return Number(stateBody[key]) || 0;
    },
    setSort(key) {
      if (this.state.sortCol === key) this.state.sortAsc = !this.state.sortAsc;
      else {
        this.state.sortCol = key;
        this.state.sortAsc = true;
      }
    },
    toggleGroup(group) { this.state.groupCollapsed[group] = !this.state.groupCollapsed[group]; },
    showBodyMenu(event, idx) {
      const width = 190;
      const height = 190;
      this.bodyMenu = {
        open: true,
        idx,
        x: Math.max(8, Math.min(event.clientX, window.innerWidth - width - 8)),
        y: Math.max(8, Math.min(event.clientY, window.innerHeight - height - 8)),
      };
    },
    hideBodyMenu() { this.bodyMenu.open = false; this.bodyMenu.idx = null; },
    setDisplayFrameOverride(idx, value) {
      const key = String(idx);
      if (value === "auto") {
        delete this.state.displayFrameOverrides[key];
      } else if (value === "inertial") {
        this.state.displayFrameOverrides[key] = { mode: "inertial" };
      } else if (String(value).startsWith("body:")) {
        const refIdx = Number(String(value).slice(5));
        if (Number.isFinite(refIdx) && !this.sameBodyIndex(refIdx, idx)) {
          this.state.displayFrameOverrides[key] = { mode: "body", refIdx };
        }
      }
      this.syncWorkerSettings(true);
    },
    setBodyMenuDisplayFrame(value) {
      if (this.bodyMenu.idx == null) return;
      this.setDisplayFrameOverride(this.bodyMenu.idx, value);
    },
    openVisualEditorFromMenu() {
      const idx = this.bodyMenu.idx;
      this.hideBodyMenu();
      this.openVisualEditor(idx);
    },
    openVisualEditor(idx) {
      const meta = this.bodyMetaByIdx(idx);
      if (!meta) return;
      this.visualEditor = {
        open: true,
        idx,
        bodyId: meta.id || `body ${idx}`,
        draft: this.visualForMeta(meta),
      };
    },
    closeVisualEditor() {
      this.visualEditor.open = false;
      this.visualEditor.idx = null;
      this.visualEditor.bodyId = "";
      this.visualEditor.draft = null;
    },
    resetVisualDraft() {
      if (!this.visualEditor.open) return;
      const meta = this.bodyMetaByIdx(this.visualEditor.idx);
      const rawRadius = Number(this.bodyState(this.visualEditor.idx)?.r ?? meta?.r) || 0.02;
      this.visualEditor.draft = this.visualRawToDisplay(null, rawRadius);
    },
    saveVisualEditor() {
      if (!this.visualEditor.open || this.visualEditor.idx == null || !this.visualEditor.draft) return;
      const meta = this.bodyMetaByIdx(this.visualEditor.idx);
      const visual = this.visualDisplayToRaw(this.visualEditor.draft);
      if (meta) meta.visual = visual;
      if (this.state.bodyState[this.visualEditor.idx]) this.state.bodyState[this.visualEditor.idx].visual = visual;
      this.sendSetVisualCommand(this.visualEditor.idx, meta?.id, visual);
      this.bumpScene();
      this.closeVisualEditor();
    },
    focusMenuBody() {
      this.state.focusBodyIdx = this.bodyMenu.idx;
      this.fitOrbitToBody(this.bodyMenu.idx);
      this.hideBodyMenu();
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings(true);
    },
    referenceMenuBody() {
      this.state.referenceBodyIdx = this.bodyMenu.idx;
      this.spawn.frame = "reference";
      if (this.state.focusBodyIdx != null) this.fitOrbitToBody(this.state.focusBodyIdx);
      else this.state.viewExtentOverride = null;
      this.hideBodyMenu();
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings(true);
    },
    handleDocumentKeydown(event) {
      if (event.key === "Escape") this.hideBodyMenu();
    },
    distanceBetweenBodies(aIdx, bIdx) {
      const a = this.currentBodyPoint(aIdx);
      const b = this.currentBodyPoint(bIdx);
      if (!a || !b) return null;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const dz = a.z - b.z;
      return Math.sqrt(dx * dx + dy * dy + dz * dz);
    },
    currentBodyPoint(idx) {
      const body = this.state.bodyState[idx];
      return body ? this.point3D(body) : null;
    },
    fitOrbitToBody(idx) {
      if (this.state.referenceBodyIdx != null && this.state.referenceBodyIdx !== idx) {
        const distance = this.distanceBetweenBodies(idx, this.state.referenceBodyIdx);
        if (distance != null && distance > 0) {
          this.state.viewExtentOverride = distance * 1.35;
          return;
        }
      }
      let best = null;
      for (const meta of this.state.bodies) {
        if (meta.idx === idx) continue;
        const distance = this.distanceBetweenBodies(idx, meta.idx);
        if (distance == null || distance <= 0) continue;
        if (best == null || distance < best) best = distance;
      }
      if (best != null) this.state.viewExtentOverride = best * 2.5;
    },
    fitAll() {
      this.state.focusBodyIdx = null;
      this.state.viewExtentOverride = null;
      this.$refs.orbitView?.fitAll();
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings(true);
    },
    setProjection(projection) {
      this.state.projection = projection;
      this.$refs.orbitView?.setProjection(projection);
      this.broadcastSharedSettings(true);
    },
    openPopout() {
      window.open(`${location.origin}${location.pathname}?viewer=1&v=${Date.now()}`, "cde2_orbit_viewer", "width=1100,height=760");
    },
    setTrailLength(value) {
      this.state.maxTrail = clamp(Math.round(Number(value) || this.state.maxTrail), 1, 20000);
      localStorage.setItem("cde2.trailLength", String(this.state.maxTrail));
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings();
    },
    trimAllTrails() {
      for (const key of Object.keys(this.state.trails)) {
        const trail = this.state.trails[key];
        if (trail && trail.length > this.state.maxTrail) {
          trail.splice(0, trail.length - this.state.maxTrail);
          this.refreshTrailSampleTime(trail);
        }
      }
    },
    refreshTrailSampleTime(trail) {
      if (!trail) return;
      trail._lastSampleT = null;
      for (let i = trail.length - 1; i >= 0; i -= 1) {
        if (trail[i]?.sampled !== false && trail[i].t != null) {
          trail._lastSampleT = Number(trail[i].t);
          return;
        }
      }
    },
    setTrailSampleInterval(value) {
      this.state.trailSampleInterval = clamp(Number(value) || 0, 0, FUTURE_HORIZON_MAX);
      localStorage.setItem("cde2.trailSampleInterval", String(this.state.trailSampleInterval));
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings();
    },
    setTableRefreshHz(value) {
      this.state.tableRefreshHz = clamp(Number(value) || TABLE_REFRESH_HZ_DEFAULT, 0.2, 60);
      localStorage.setItem("cde2.tableRefreshHz", String(this.state.tableRefreshHz));
      this.syncWorkerSettings(true);
      this.broadcastSharedSettings();
    },
    appendTrailPoint(trail, point) {
      if (!trail || !point) return;
      const currentT = Number(point.t);
      const interval = Number(this.state.trailSampleInterval) || 0;
      let last = trail.length ? trail[trail.length - 1] : null;
      if (last && Number.isFinite(currentT) && Number.isFinite(Number(last.t)) && currentT < Number(last.t) - 1.0e-9) {
        trail.length = 0;
        trail._lastSampleT = null;
        last = null;
      }
      if (!Number.isFinite(currentT) || interval <= 0 || trail.length === 0) {
        point.sampled = true;
        trail.push(point);
        if (Number.isFinite(currentT)) trail._lastSampleT = currentT;
        if (trail.length > this.state.maxTrail) {
          trail.splice(0, trail.length - this.state.maxTrail);
          this.refreshTrailSampleTime(trail);
        }
        return;
      }
      if (!Number.isFinite(Number(trail._lastSampleT))) this.refreshTrailSampleTime(trail);
      const lastSampleT = Number(trail._lastSampleT);
      if (!Number.isFinite(lastSampleT) || currentT - lastSampleT >= interval - 1.0e-9) {
        point.sampled = true;
        if (last?.sampled === false) trail[trail.length - 1] = point;
        else trail.push(point);
        trail._lastSampleT = currentT;
      } else if (last?.sampled === false) {
        point.sampled = false;
        trail[trail.length - 1] = point;
      } else {
        point.sampled = false;
        trail.push(point);
      }
      if (trail.length > this.state.maxTrail) {
        trail.splice(0, trail.length - this.state.maxTrail);
        this.refreshTrailSampleTime(trail);
      }
    },
    compactTrailByAge(trail, now, force) {
      if (!trail || trail.length < 3 || (!force && !this.state.historyCompactEnabled)) return false;
      const nearAge = Math.max(0, Number(this.state.historyNearAge) || 0);
      const midAge = Math.max(nearAge, Number(this.state.historyMidAge) || nearAge);
      const midInterval = Math.max(0, Number(this.state.historyMidInterval) || 0);
      const farInterval = Math.max(0, Number(this.state.historyFarInterval) || 0);
      const out = [];
      const lastKeys = {};
      let changed = false;
      const tail = trail[trail.length - 1];
      for (const point of trail) {
        if (!point) continue;
        if (point === tail || point.t == null || point.sampled === false) {
          out.push(point);
          continue;
        }
        const t = Number(point.t);
        if (!Number.isFinite(t) || !Number.isFinite(now) || now < t) {
          out.push(point);
          continue;
        }
        const age = now - t;
        let interval = 0;
        let region = "near";
        if (age > midAge) {
          interval = farInterval;
          region = "far";
        } else if (age > nearAge) {
          interval = midInterval;
          region = "mid";
        }
        if (interval <= 0) {
          out.push(point);
          continue;
        }
        const key = `${region}:${Math.floor(t / interval)}`;
        if (lastKeys[region] !== key) {
          out.push(point);
          lastKeys[region] = key;
        } else {
          changed = true;
        }
      }
      if (changed) {
        trail.length = 0;
        trail.push(...out);
        this.refreshTrailSampleTime(trail);
      }
      return changed;
    },
    compactHistoryNow(force) {
      if (!force && !this.state.historyCompactEnabled) return;
      this.streamWorker?.postMessage({ type: "compact_history" });
    },
    maybeCompactHistory(now) {
      if (!this.state.historyCompactEnabled) return;
      const t = Number(now);
      if (!Number.isFinite(t)) return;
      if (t + 1.0e-9 < this.state.nextHistoryCompactT) return;
      this.compactHistoryNow(false);
      const far = Math.max(1, Number(this.state.historyFarInterval) || 1);
      this.state.nextHistoryCompactT = t + Math.min(60, Math.max(5, far * 0.25));
    },
    setHistoryNumber(key, displayValue) {
      this.state[key] = Math.max(0, Number(this.displayTimeToRaw(displayValue)) || 0);
      const storageMap = {
        historyNearAge: "cde2.historyNearAge",
        historyMidAge: "cde2.historyMidAge",
        historyMidInterval: "cde2.historyMidInterval",
        historyFarInterval: "cde2.historyFarInterval",
      };
      localStorage.setItem(storageMap[key], String(this.state[key]));
      this.syncWorkerSettings(false);
      if (this.state.historyCompactEnabled) this.compactHistoryNow(true);
      this.broadcastSharedSettings();
    },
    toggleHistoryCompact(value) {
      this.state.historyCompactEnabled = Boolean(value);
      localStorage.setItem("cde2.historyCompactEnabled", this.state.historyCompactEnabled ? "1" : "0");
      this.syncWorkerSettings(false);
      if (this.state.historyCompactEnabled) this.compactHistoryNow(true);
      this.broadcastSharedSettings();
    },
    clearHistoryTrails() {
      this.streamWorker?.postMessage({ type: "clear_history" });
      this.bumpScene();
      if (this.syncChannel && !this.applyingRemoteSync) {
        this.syncVersion += 1;
        this.postSyncMessage({ kind: "clear_history", syncVersion: this.syncVersion });
      }
    },
    setFutureHorizon(value) {
      this.state.futureHorizon = clamp(Math.round(Number(value) || 0), 0, FUTURE_HORIZON_MAX);
      localStorage.setItem("cde2.futureHorizon", String(this.state.futureHorizon));
      this.scheduleFutureSettingsCommand();
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings();
    },
    setFutureSamples(value) {
      this.state.futureSamples = clamp(Math.round(Number(value) || this.state.futureSamples), 16, FUTURE_SAMPLES_MAX);
      localStorage.setItem("cde2.futureSamples", String(this.state.futureSamples));
      this.scheduleFutureSettingsCommand();
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings();
    },
    setFutureRefresh(value) {
      let parsed = Number(value);
      if (!Number.isFinite(parsed) || parsed <= 0) parsed = FUTURE_REFRESH_DEFAULT;
      this.state.futureRefresh = clamp(Math.round(parsed), FUTURE_REFRESH_MIN, FUTURE_HORIZON_MAX);
      localStorage.setItem("cde2.futureRefresh", String(this.state.futureRefresh));
      this.scheduleFutureSettingsCommand();
      this.broadcastSharedSettings();
    },
    setFutureSmooth(value) {
      this.state.futureSmooth = Boolean(value);
      localStorage.setItem("cde2.futureSmooth", this.state.futureSmooth ? "1" : "0");
      this.syncWorkerSettings(true);
      this.bumpScene();
      this.broadcastSharedSettings();
    },
    scheduleFutureSettingsCommand() {
      if (this.futureSettingsTimer != null) clearTimeout(this.futureSettingsTimer);
      this.futureSettingsTimer = setTimeout(() => {
        this.futureSettingsTimer = null;
        this.sendFutureSettingsCommand();
      }, 180);
    },
    sendFutureSettingsCommand() {
      if (!this.state.ws || this.state.ws.readyState !== WebSocket.OPEN) return;
      const request = this.effectiveFutureRequest();
      const samples = clamp(Math.round(request.samples), 2, FUTURE_SAMPLES_MAX);
      const bodyCount = Math.max(1, this.state.bodies.length || 1);
      const priorityIndices = this.futurePriorityIndices();
      const priorityCount = priorityIndices.length;
      const refresh = request.horizon > 0 ? Math.max(FUTURE_REFRESH_MIN, Number(this.state.futureRefresh) || FUTURE_REFRESH_DEFAULT) : 0;
      const maxPoints = priorityCount > 0
        ? Math.min(
          FUTURE_MAX_POINTS_COMMAND_MAX,
          Math.max(FUTURE_MAX_POINTS_DEFAULT, samples * priorityCount + Math.max(0, bodyCount - priorityCount) * 2),
        )
        : Math.min(FUTURE_MAX_POINTS_COMMAND_MAX, Math.max(FUTURE_MAX_POINTS_DEFAULT, samples * bodyCount));
      this.state.ws.send(JSON.stringify({
        type: "command",
        target: "streamer",
        command: "future_settings",
        future_horizon: request.horizon,
        future_samples: samples,
        future_every: refresh,
        future_max_points: maxPoints,
        future_priority_indices: priorityIndices,
      }));
    },
    applyRuntimeTimingStatus(packet, options = {}) {
      if (!packet || typeof packet !== "object") return;
      const syncDraft = options.syncDraft !== false;
      const scale = Number(packet.time_scale);
      const fps = Number(packet.output_fps);
      const dt = Number(packet.dt_out);
      const paused = Boolean(packet.paused);
      this.state.runtimeTiming = {
        time_scale: Number.isFinite(scale) && scale > 0 ? scale : this.state.runtimeTiming.time_scale,
        output_fps: Number.isFinite(fps) && fps > 0 ? fps : this.state.runtimeTiming.output_fps,
        dt_out: Number.isFinite(dt) && dt > 0 ? dt : this.state.runtimeTiming.dt_out,
        paused,
      };
      if (Number.isFinite(scale) && scale > 0) {
        this.runtimeLastPositiveScale = scale;
        if (syncDraft && !this.runtimeTimingEditing.timeScale && (!paused || Number(this.runtimeTimingDraft.timeScale) > 0)) {
          this.runtimeTimingDraft.timeScale = Number(this.unitInputText(scale));
        }
      }
      if (syncDraft && !this.runtimeTimingEditing.outputFps && Number.isFinite(fps) && fps > 0) {
        this.runtimeTimingDraft.outputFps = Number(this.unitInputText(fps));
      }
      this.runtimePaused = paused;
    },
    runtimeTimingPayload() {
      const requestedScale = Number(this.runtimeTimingDraft.timeScale);
      const paused = this.runtimePaused || requestedScale <= 0;
      let scale = requestedScale;
      if (Number.isFinite(scale) && scale > 0) {
        this.runtimeLastPositiveScale = scale;
      } else {
        scale = this.runtimeLastPositiveScale || Number(this.state.runtimeTiming.time_scale) || 1;
      }
      const fps = Math.max(0.001, Number(this.runtimeTimingDraft.outputFps) || Number(this.state.runtimeTiming.output_fps) || 30);
      return {
        type: "command",
        target: "runtime",
        command: "runtime_timing",
        time_scale: scale,
        output_fps: fps,
        paused,
      };
    },
    sendRuntimeTimingCommand() {
      if (!this.state.ws || this.state.ws.readyState !== WebSocket.OPEN) {
        this.pushCommandEvent(false, "runtime_timing", "websocket is not connected");
        return;
      }
      this.state.ws.send(JSON.stringify(this.runtimeTimingPayload()));
    },
    toggleRuntimePaused() {
      this.runtimePaused = !this.runtimePaused;
      if (!this.runtimePaused && !(Number(this.runtimeTimingDraft.timeScale) > 0)) {
        this.runtimeTimingDraft.timeScale = Number(this.unitInputText(this.runtimeLastPositiveScale || this.state.runtimeTiming.time_scale || 1));
      }
      this.sendRuntimeTimingCommand();
    },
    resolveRuntimeJumpInput(raw) {
      const text = String(raw || "").trim();
      if (!text) throw new Error("jump input is blank");
      const targetMatch = text.match(/^t\s*=\s*(-?\d+(?:\.\d+)?)\s*$/i);
      if (targetMatch) {
        const target = Number(targetMatch[1]);
        if (!Number.isFinite(target)) throw new Error("target time is invalid");
        if (target < Number(this.state.simTime) - 1.0e-9) throw new Error("target time is before current time");
        return { fields: { target_time: target }, targetTime: target, mode: "target" };
      }
      const duration = parseDurationSeconds(text);
      if (duration != null) {
        if (duration < -1.0e-9) throw new Error("duration cannot move backward");
        const delta = Math.max(0, duration);
        return { fields: { delta_seconds: delta }, targetTime: Number(this.state.simTime) + delta, mode: "duration" };
      }
      const targetStamp = parseAbsoluteMillis(text);
      if (targetStamp == null) throw new Error("use a duration, t=<seconds>, ISO date, or UTCGregorian date");
      const basis = this.state.streamInfo?.time_basis;
      const epochStamp = parseAbsoluteMillis(basis?.epoch_utcgregorian || "");
      if (epochStamp == null) throw new Error("absolute date jump requires stream time_basis");
      const target = (targetStamp - epochStamp) / 1000;
      if (target < Number(this.state.simTime) - 1.0e-9) throw new Error("target date is before current time");
      return { fields: { target_time: target }, targetTime: target, mode: "date" };
    },
    parseRuntimeJumpInput(raw) {
      return this.resolveRuntimeJumpInput(raw).fields;
    },
    samePreviewTarget(a, b) {
      if (a == null || b == null) return a == null && b == null;
      const aa = Number(a);
      const bb = Number(b);
      if (!Number.isFinite(aa) || !Number.isFinite(bb)) return false;
      const scale = Math.max(1, Math.abs(aa), Math.abs(bb));
      return Math.abs(aa - bb) <= scale * 1.0e-9;
    },
    postSeekPreviewTarget(targetTime) {
      if (!this.streamWorker) return;
      this.streamWorker.postMessage({ type: "set_seek_preview", targetTime });
    },
    setRuntimeSeekPreviewTarget(targetTime) {
      const target = Number(targetTime);
      if (!Number.isFinite(target)) {
        this.clearRuntimeSeekPreview();
        return;
      }
      const changed = !this.samePreviewTarget(this.runtimeSeekPreviewLastTarget, target);
      this.runtimeSeekPreview = {
        targetTime: target,
        count: changed ? null : this.runtimeSeekPreview.count,
        error: "",
        pending: changed || this.runtimeSeekPreview.pending,
      };
      if (changed) {
        this.runtimeSeekPreviewLastTarget = target;
        this.postSeekPreviewTarget(target);
      }
    },
    clearRuntimeSeekPreview(error = "") {
      if (this.runtimeSeekPreviewLastTarget != null) {
        this.postSeekPreviewTarget(null);
        this.runtimeSeekPreviewLastTarget = null;
      }
      this.runtimeSeekPreview = { targetTime: null, count: null, error, pending: false };
    },
    refreshRuntimeSeekPreview() {
      const text = String(this.runtimeSeekInput || "").trim();
      if (!text) {
        this.runtimeSeekPreviewSuppressText = "";
        this.clearRuntimeSeekPreview();
        return;
      }
      if (this.runtimeSeekPreviewSuppressText && text === this.runtimeSeekPreviewSuppressText) {
        this.clearRuntimeSeekPreview();
        return;
      }
      try {
        const resolved = this.resolveRuntimeJumpInput(text);
        this.setRuntimeSeekPreviewTarget(resolved.targetTime);
      } catch (error) {
        this.clearRuntimeSeekPreview(error?.message || String(error));
      }
    },
    updateRuntimeSeekPreviewFromFrame(frame) {
      if (!frame || !this.runtimeSeekPreview) return;
      const target = Number(frame.previewTargetTime);
      const current = Number(this.runtimeSeekPreview.targetTime);
      if (!Number.isFinite(target) || !Number.isFinite(current) || !this.samePreviewTarget(target, current)) return;
      this.runtimeSeekPreview = {
        targetTime: current,
        count: Math.max(0, Math.floor(Number(frame.previewBodyCount) || 0)),
        error: "",
        pending: false,
      };
    },
    runtimeSeekPayload(fields) {
      return {
        type: "command",
        target: "runtime",
        command: "runtime_seek",
        pause_after: true,
        ...fields,
      };
    },
    sendRuntimeSeek(fields) {
      if (!this.state.ws || this.state.ws.readyState !== WebSocket.OPEN) {
        this.pushCommandEvent(false, "runtime_seek", "websocket is not connected");
        return;
      }
      this.state.ws.send(JSON.stringify(this.runtimeSeekPayload(fields)));
    },
    sendRuntimeStep(deltaSeconds) {
      this.sendRuntimeSeek({ delta_seconds: deltaSeconds });
    },
    sendRuntimeJump() {
      try {
        const resolved = this.resolveRuntimeJumpInput(this.runtimeSeekInput);
        this.sendRuntimeSeek(resolved.fields);
      } catch (error) {
        this.pushCommandEvent(false, "runtime_seek", error?.message || String(error));
      }
    },
    applyRuntimeSeekStatus(packet) {
      if (!packet || typeof packet !== "object") return;
      if (packet.ok === false) return;
      const target = Number(packet.target_time);
      if (Number.isFinite(target)) this.state.simTime = target;
      this.runtimeSeekPreviewSuppressText = String(this.runtimeSeekInput || "").trim();
      this.clearRuntimeSeekPreview();
      if ("paused" in packet) {
        const paused = Boolean(packet.paused);
        this.runtimePaused = paused;
        this.state.runtimeTiming = { ...this.state.runtimeTiming, paused };
      }
    },
    sendSetVisualCommand(idx, bodyId, visual) {
      if (!this.state.ws || this.state.ws.readyState !== WebSocket.OPEN) {
        this.pushCommandEvent(false, "set_visual", "websocket is not connected");
        return;
      }
      this.state.ws.send(JSON.stringify({
        type: "command",
        target: "streamer",
        command: "set_visual",
        idx,
        source_index: idx,
        body_id: bodyId,
        visual,
      }));
    },
    effectiveFutureRequest() {
      const requests = [
        {
          horizon: Number(this.state.futureHorizon) || 0,
          samples: Number(this.state.futureSamples) || 2,
        },
      ];
      for (const settings of Object.values(this.state.trajectoryOverrides)) {
        requests.push({
          horizon: Number(settings.futureHorizon) || 0,
          samples: Number(settings.futureSamples) || 2,
        });
      }
      for (const idx of this.futurePriorityIndices()) {
        const period = this.orbitPeriodSeconds(idx);
        if (!(period > 0)) continue;
        const settings = this.state.trajectoryOverrides[idx] || this.state.trajectoryOverrides[String(idx)] || this.globalTrajectorySettings();
        const bodyHorizon = Number(settings.futureHorizon) || 0;
        if (bodyHorizon <= 0) continue;
        const periodSamples = Math.ceil((bodyHorizon / period) * FUTURE_AUTO_POINTS_PER_CYCLE + 1);
        requests.push({
          horizon: bodyHorizon,
          samples: Math.max(Number(settings.futureSamples) || 2, periodSamples),
        });
      }
      const horizon = requests.reduce((max, request) => Math.max(max, request.horizon), 0);
      let samples = 2;
      for (const request of requests) {
        const requestedSamples = Math.max(2, Number(request.samples) || 2);
        if (horizon > 0 && request.horizon > 0) {
          const intervals = Math.max(1, requestedSamples - 1);
          samples = Math.max(samples, Math.ceil(intervals * (horizon / request.horizon) + 1));
        } else {
          samples = Math.max(samples, requestedSamples);
        }
      }
      return { horizon, samples };
    },
    futurePriorityIndices() {
      const indices = new Set();
      const add = (value) => {
        const idx = Number(value);
        if (Number.isFinite(idx)) indices.add(idx);
      };
      for (const idx of Object.keys(this.state.trajectoryOverrides || {})) add(idx);
      for (const [idx, selected] of Object.entries(this.state.trajectorySelection || {})) {
        if (selected) add(idx);
      }
      add(this.state.focusBodyIdx);
      add(this.state.referenceBodyIdx);
      const live = new Set(this.state.bodies.map((body) => String(Number(body.idx))));
      return Array.from(indices).filter((idx) => live.has(String(idx)));
    },
    primaryBodyIdx() {
      if (!this.state.bodies.length) return -1;
      const idx = Number(this.state.bodies[0].idx);
      return Number.isFinite(idx) ? idx : -1;
    },
    selectedSpawnFrameIndex() {
      if (this.spawn.frame === "primary") return this.primaryBodyIdx();
      if (this.spawn.frame === "reference") {
        const meta = this.bodyMetaByIdx(this.state.referenceBodyIdx);
        const idx = meta ? Number(meta.idx) : NaN;
        return Number.isFinite(idx) ? idx : -1;
      }
      if (this.spawn.frame === "focus") {
        const meta = this.bodyMetaByIdx(this.state.focusBodyIdx);
        const idx = meta ? Number(meta.idx) : NaN;
        return Number.isFinite(idx) ? idx : -1;
      }
      return -1;
    },
    validateSpawnFrame(frameIdx) {
      if (this.spawn.frame === "reference" && frameIdx < 0) throw new Error("Frame is reference, but no reference body is set");
      if (this.spawn.frame === "focus" && frameIdx < 0) throw new Error("Frame is focus, but no focused body is set");
      if (this.spawn.frame === "primary" && frameIdx < 0) throw new Error("Frame is primary, but no primary body is available");
      if (this.spawn.mode === "orbit" && this.spawn.frame === "inertial") throw new Error("elements mode needs a body frame; choose reference, focus, or primary");
      if (this.spawn.mode === "orbit" && frameIdx < 0) throw new Error("elements mode needs a valid central body frame");
    },
    positiveBodyMass(idx) {
      const body = this.state.bodyState[idx];
      const meta = this.bodyMetaByIdx(idx);
      const mass = Number(body?.m != null ? body.m : meta?.m);
      return Number.isFinite(mass) && mass > 0 ? mass : 0;
    },
    positiveBodyRadius(idx) {
      const body = this.state.bodyState[idx];
      const meta = this.bodyMetaByIdx(idx);
      const radius = Number(body?.r != null ? body.r : meta?.r);
      return Number.isFinite(radius) && radius > 0 ? radius : 0;
    },
    degToRad(degrees) { return Number(degrees) * Math.PI / 180; },
    solveKeplerEllipse(meanAnomaly, eccentricity) {
      const twoPi = Math.PI * 2;
      const M = ((meanAnomaly % twoPi) + twoPi) % twoPi;
      let E = eccentricity < 0.8 ? M : Math.PI;
      for (let n = 0; n < 12; n += 1) {
        const f = E - eccentricity * Math.sin(E) - M;
        const fp = 1 - eccentricity * Math.cos(E);
        if (Math.abs(fp) < 1.0e-14) break;
        const dE = f / fp;
        E -= dE;
        if (Math.abs(dE) < 1.0e-12) break;
      }
      return E;
    },
    eccentricAnomalyFromTrue(trueAnomaly, eccentricity) {
      const cosNu = Math.cos(trueAnomaly);
      const sinNu = Math.sin(trueAnomaly);
      const denom = 1 + eccentricity * cosNu;
      if (Math.abs(denom) < 1.0e-15) return Math.PI;
      const root = Math.sqrt(Math.max(0, 1 - eccentricity * eccentricity));
      return Math.atan2(root * sinNu / denom, (eccentricity + cosNu) / denom);
    },
    rotatePerifocal(x, y, inc, raan, argp) {
      const cosO = Math.cos(raan);
      const sinO = Math.sin(raan);
      const cosI = Math.cos(inc);
      const sinI = Math.sin(inc);
      const cosW = Math.cos(argp);
      const sinW = Math.sin(argp);
      return {
        x: (cosO * cosW - sinO * sinW * cosI) * x + (-cosO * sinW - sinO * cosW * cosI) * y,
        y: (sinO * cosW + cosO * sinW * cosI) * x + (-sinO * sinW + cosO * cosW * cosI) * y,
        z: (sinW * sinI) * x + (cosW * sinI) * y,
      };
    },
    orbitalElementsToState(frameIdx) {
      const centralMass = this.positiveBodyMass(frameIdx);
      const mu = Number(this.state.G || 0) * centralMass;
      if (!Number.isFinite(mu) || mu <= 0) throw new Error("central body has no positive GM");
      const a = this.displayDistanceToRaw(this.spawn.a);
      const eccentricity = Number(this.spawn.e);
      if (!Number.isFinite(a) || a <= 0) throw new Error("a must be positive");
      if (!Number.isFinite(eccentricity) || eccentricity < 0 || eccentricity >= 1) throw new Error("e must be in [0, 1)");
      const centralRadius = this.positiveBodyRadius(frameIdx);
      const periapsis = a * (1 - eccentricity);
      if (centralRadius > 0 && periapsis <= centralRadius) {
        throw new Error(`periapsis is inside ${this.bodyName(frameIdx)}; q must be > ${this.fmt(this.rawDistanceToDisplay(centralRadius), 5)} ${this.distanceUnit}`);
      }
      const inc = this.degToRad(this.spawn.inc);
      const raan = this.degToRad(this.spawn.raan);
      const argp = this.degToRad(this.spawn.argp);
      const phi = this.degToRad(this.spawn.phi);
      const elapsed = this.displayTimeToRaw(this.spawn.time);
      const n = Math.sqrt(mu / (a * a * a));
      const E0 = this.eccentricAnomalyFromTrue(phi, eccentricity);
      const M0 = E0 - eccentricity * Math.sin(E0);
      const E = this.solveKeplerEllipse(M0 + n * elapsed, eccentricity);
      const cosE = Math.cos(E);
      const sinE = Math.sin(E);
      const root = Math.sqrt(Math.max(0, 1 - eccentricity * eccentricity));
      const denom = Math.max(1.0e-15, 1 - eccentricity * cosE);
      const xOrb = a * (cosE - eccentricity);
      const yOrb = a * root * sinE;
      const vxOrb = -a * n * sinE / denom;
      const vyOrb = a * n * root * cosE / denom;
      const r = this.rotatePerifocal(xOrb, yOrb, inc, raan, argp);
      const v = this.rotatePerifocal(vxOrb, vyOrb, inc, raan, argp);
      return { x: r.x, y: r.y, z: r.z, vx: v.x, vy: v.y, vz: v.z };
    },
    spawnStateVector(frameIdx) {
      if (this.spawn.mode === "orbit") return this.orbitalElementsToState(frameIdx);
      return {
        x: this.displayDistanceToRaw(this.spawn.x),
        y: this.displayDistanceToRaw(this.spawn.y),
        z: this.displayDistanceToRaw(this.spawn.z),
        vx: this.displayVelocityToRaw(this.spawn.vx),
        vy: this.displayVelocityToRaw(this.spawn.vy),
        vz: this.displayVelocityToRaw(this.spawn.vz),
      };
    },
    pushCommandEvent(ok, command, error) {
      this.state.events.push({ type: "command_ack", ok, command, error });
    },
    nextSpawnId() {
      do {
        this.spawnCounter += 1;
      } while (this.state.bodies.some((body) => body.id === `probe_${this.spawnCounter}`));
      return `probe_${this.spawnCounter}`;
    },
    sendAddBodyCommand() {
      if (!this.state.ws || this.state.ws.readyState !== WebSocket.OPEN) return;
      const frameIdx = this.selectedSpawnFrameIndex();
      const frameMode = this.spawn.frame;
      const frameMeta = this.bodyMetaByIdx(frameIdx);
      let vector;
      try {
        this.validateSpawnFrame(frameIdx);
        vector = this.spawnStateVector(frameIdx);
      } catch (err) {
        this.pushCommandEvent(false, "add_body", err.message || String(err));
        return;
      }
      const rawId = this.spawn.id || this.nextSpawnId();
      this.state.ws.send(JSON.stringify({
        type: "command",
        target: "streamer",
        command: "add_body",
        body_id: rawId,
        display_name: rawId,
        group: this.spawn.group,
        frame_mode: frameMode,
        frame_idx: frameIdx,
        frame_body_id: frameMeta ? frameMeta.id : null,
        radius: Math.max(0, this.displayDistanceToRaw(this.spawn.radius)),
        visual: this.visualDisplayToRaw(this.spawn.visual),
        x: vector.x,
        y: vector.y,
        z: vector.z,
        vx: vector.vx,
        vy: vector.vy,
        vz: vector.vz,
      }));
      this.spawn.id = this.nextSpawnId();
    },
    eventLabel(event) {
      if (event.type === "command_ack") return "cmd";
      if (event.type === "maneuver_plan") return "plan";
      if (event.type === "maneuver_commit") return "burn";
      if (event.type === "maneuver_complete") return "done";
      if (event.type === "runtime_timing") return "time";
      if (event.type === "runtime_seek") return "seek";
      return `t=${this.fmt(event.t, 3)}`;
    },
    eventDetail(event) {
      if (event.type === "command_ack") {
        return `${event.ok ? "ok" : "failed"}: ${event.command || "command"}${event.error ? ` | ${event.error}` : ""}`;
      }
      if (event.type === "runtime_timing") {
        return `${event.ok ? "ok" : "failed"}: ${event.paused ? "paused" : "run"} ${this.fmt(event.time_scale, 4)}x @ ${this.fmt(event.output_fps, 3)} fps${event.error ? ` | ${event.error}` : ""}`;
      }
      if (event.type === "runtime_seek") {
        const target = Number.isFinite(Number(event.target_time)) ? `t=${this.fmt(event.target_time, 3)}` : "queued";
        const delta = Number.isFinite(Number(event.delta_seconds)) ? ` +${this.fmt(event.delta_seconds, 3)}s` : "";
        return `${event.ok ? "ok" : "failed"}: ${target}${delta}${event.paused ? " paused" : ""}${event.error ? ` | ${event.error}` : ""}`;
      }
      if (["maneuver_plan", "maneuver_commit", "maneuver_complete"].includes(event.type)) {
        return `${event.ok === false ? "failed" : "ok"}: ${event.command || event.type} ${event.body_id || ""}${event.error ? ` | ${event.error}` : ""}`;
      }
      return `collision: body ${event.p1} -> body ${event.p2}`;
    },
  },
};
</script>
