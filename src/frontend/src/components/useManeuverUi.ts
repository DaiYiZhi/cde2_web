import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useManeuverInteractionStore } from "../stores/maneuverInteraction";
import type { ManeuverEditCommand } from "../types/maneuvers";
import { maneuverOwnerId } from "../domain/maneuverSession";
import { useWorkspaceStore } from "../stores/workspace";

export function useManeuverUi() {
  const interaction = useManeuverInteractionStore();
  const workspace = useWorkspaceStore();
  const editing = ref(false);
  let field: HTMLElement | null = null;
  let acquisition: Promise<void> | null = null;
  let suppressBlurWrite = false;
  const locked = computed(() => !interaction.state.online || !!interaction.state.gestureOwner && (!editing.value || interaction.state.gestureOwner !== interaction.port.windowId));
  const editingLocation = computed(() => interaction.state.gestureOwner === maneuverOwnerId ? "主窗口" : "Popout");
  const predictionLabel = computed(() => {
    const state = interaction.state, preview = state.displayPreview;
    if (!preview) return "等待预览";
    if (preview.purpose === "interactive") return "局部预览 · 更新中";
    if (preview.complete === false) return "完整预览计算中";
    return state.previewStale ? "上次预览 · 待更新" : "完整预览就绪";
  });
  const predictionCoverage = computed(() => {
    const preview = interaction.state.displayPreview;
    const end = preview?.coverage_end_s ?? preview?.times_s.at(-1);
    return end == null ? "" : `已预测至 t=${end.toFixed(1)} s`;
  });
  async function run(command: ManeuverEditCommand): Promise<unknown> {
    if (suppressBlurWrite && ["settings","segment","time","delta","direction","duration"].includes(command.op)) return;
    const granted = acquisition;
    try { if (granted) await granted; if (command.op !== "end") interaction.localError = ""; return await interaction.port.execute(command); }
    catch (cause) { interaction.localError = String(cause); return undefined; }
  }
  function focus(event: FocusEvent): void {
    const target = event.target;
    if (!(target instanceof HTMLInputElement) || ["file","checkbox"].includes(target.type)) return;
    field = target; editing.value = true;
    acquisition = interaction.port.beginGesture();
    void acquisition.catch((cause) => { interaction.localError = String(cause); target.blur(); });
  }
  function blur(event: FocusEvent): void {
    if (event.target !== field) return;
    field = null; editing.value = false; void run({op:"end"}); acquisition = null;
  }
  function cancel(event?: KeyboardEvent): void {
    if (!field) return;
    event?.preventDefault(); const target = field; field = null; editing.value = false; suppressBlurWrite = true;
    void run({op:"cancel"}); acquisition = null; target.blur();
    queueMicrotask(() => { suppressBlurWrite = false; });
  }
  function key(event: KeyboardEvent): void { if (event.key === "Escape") cancel(event); else if (event.key === "Enter") field?.blur(); }
  watch([() => interaction.state.instanceId, () => interaction.state.contextRevision,
    () => interaction.state.viewReferenceBodyId, () => workspace.projection], () => cancel());
  const windowBlur = () => cancel();
  window.addEventListener("blur", windowBlur);
  onBeforeUnmount(() => { window.removeEventListener("blur", windowBlur); cancel(); });
  return {interaction,locked,editingLocation,predictionLabel,predictionCoverage,run,focus,blur,key};
}
