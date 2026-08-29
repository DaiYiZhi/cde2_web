// Keep the Playwright dependency owned by the frontend package while the
// browser specifications remain grouped with the repository-wide tests.
export { expect, test } from "@playwright/test";
export type { Browser, Page, WebSocketRoute } from "@playwright/test";
