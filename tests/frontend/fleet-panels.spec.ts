import { expect, test, type WebSocketRoute } from "../../src/frontend/test-support/playwright";

test("the fleet object list keeps scrolling, keyboard traversal and reference selection bounded", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  let resolveSocket!: (value: WebSocketRoute) => void;
  const socket = new Promise<WebSocketRoute>(resolve => { resolveSocket = resolve; });
  await page.routeWebSocket(/\/ws$/, peer => { peer.onMessage(() => {}); resolveSocket(peer); });
  await page.goto("/static/");
  const peer = await socket;
  const bodies = Array.from({ length: 1024 }, (_, idx) => ({
    idx, id: `Ship-${idx}`, body_id: `ship_${idx}`, group: "ship", m: 0, r: 1,
  }));
  peer.send(JSON.stringify({ type: "init", bodies, G: 0, units: { position: "m" } }));

  const panel = page.getByTestId("object-list-panel");
  const rows = panel.getByRole("listitem");
  const list = panel.locator(".object-list");
  const first = panel.getByRole("button", { name: "Focus Ship-0", exact: true });
  const last = panel.getByRole("button", { name: "Focus Ship-1023", exact: true });
  await expect(rows.first()).toHaveAttribute("aria-setsize", "1024");
  await expect(rows.first()).toHaveAttribute("aria-posinset", "1");
  await expect.poll(() => rows.count()).toBeLessThan(40);
  await first.focus();
  await page.keyboard.press("End");
  await expect(last).toBeFocused();
  await expect(last).toBeInViewport();
  await page.keyboard.press("Enter");
  await expect(last).toHaveAttribute("aria-pressed", "true");

  await list.evaluate(element => { element.scrollTop = 0; });
  await expect(first).toBeInViewport();
  await expect(last).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  const previous = panel.getByRole("button", { name: "Focus Ship-1022", exact: true });
  await expect(previous).toBeFocused();
  await page.keyboard.press("Home");
  await expect(first).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(panel.getByRole("button", { name: "Focus Ship-1", exact: true })).toBeFocused();

  await panel.getByRole("button", { name: "Set reference" }).click();
  const filter = page.getByPlaceholder("Filter bodies");
  await filter.fill("Ship-1023");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toHaveAttribute("aria-setsize", "1");
  await expect(last).toHaveAttribute("aria-pressed", "true");
  await expect(last).toContainText("REF");
  peer.send(JSON.stringify({ type: "init", bodies: bodies.slice(0, 3), G: 0 }));
  await expect(panel).toContainText("No matching objects");
  await expect(panel.getByRole("button", { name: "Inertial" })).toBeDisabled();
  await filter.fill("");
  await expect(rows).toHaveCount(3);
});
