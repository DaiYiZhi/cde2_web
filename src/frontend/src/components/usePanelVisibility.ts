import { onBeforeUnmount, onMounted, ref, type Ref } from "vue";

/** Includes scrolling the panel out of view and closing its containing dialog. */
export function usePanelVisibility(element: Ref<HTMLElement | null>) {
  const visible = ref(false);
  let observer: IntersectionObserver;
  onMounted(() => {
    observer = new IntersectionObserver(([entry]) => { visible.value = !!entry?.isIntersecting; });
    if (element.value) observer.observe(element.value);
  });
  onBeforeUnmount(() => observer?.disconnect());
  return visible;
}
