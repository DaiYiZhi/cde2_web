export type ThemeName = "dark" | "light";

// Canvas, WebGL and SVG consumers cannot read CSS custom properties cheaply,
// so every data-visualization color lives here and is selected by theme.
export interface ScenePalette {
  name: ThemeName;
  grid: string;
  gridOpacity: number;
  axes: { x: string; y: string; z: string };
  axisOpacity: number;
  maneuver: string;
  referenceTrack: string;
  groups: Readonly<Record<string, string>>;
  gizmo: { fill: string; selectedText: string };
  chart: { line: string; grid: string; tick: string };
}

export const SCENE_PALETTES: Readonly<Record<ThemeName, ScenePalette>> = {
  dark: {
    name: "dark",
    grid: "#6c7fa6",
    gridOpacity: 0.22,
    axes: { x: "#ff6b81", y: "#3ddc97", z: "#5b9bff" },
    axisOpacity: 0.6,
    maneuver: "#ffa94d",
    referenceTrack: "#8d9ab3",
    groups: {
      star: "#ffc857",
      planet: "#5b9bff",
      dwarf_planet: "#aab4c5",
      moon: "#8fb3ff",
      asteroid: "#e0a060",
      kbo: "#3cc7e6",
      ship: "#ff6fb5",
      probe: "#3ddc97",
      debris: "#b98cff",
      unknown: "#9aa5b8",
    },
    gizmo: { fill: "#101624", selectedText: "#0b0f18" },
    chart: { line: "#6ea2ff", grid: "rgb(255 255 255 / 8%)", tick: "#93a0b8" },
  },
  light: {
    name: "light",
    grid: "#a7b4c8",
    gridOpacity: 0.24,
    axes: { x: "#bf5869", y: "#328570", z: "#326cdb" },
    axisOpacity: 0.5,
    maneuver: "#b66b1f",
    referenceTrack: "#7c899c",
    groups: {
      star: "#a96c0b",
      planet: "#326cdb",
      dwarf_planet: "#737d90",
      moon: "#5474a4",
      asteroid: "#a16c32",
      kbo: "#087e99",
      ship: "#bd3b87",
      probe: "#22845a",
      debris: "#8952b6",
      unknown: "#758195",
    },
    gizmo: { fill: "#ffffff", selectedText: "#ffffff" },
    chart: { line: "#326cdb", grid: "#e2e8f1", tick: "#5d6b82" },
  },
};

export function groupColor(palette: ScenePalette, group: string): string {
  return palette.groups[group] || palette.groups.unknown!;
}

export function axisColors(palette: ScenePalette): [string, string, string] {
  return [palette.axes.x, palette.axes.y, palette.axes.z];
}
