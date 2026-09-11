const params = new URLSearchParams(window.location.search);
export const maneuverWindowId = crypto.randomUUID();
export const maneuverSessionId = params.get("maneuverSession") || crypto.randomUUID();
export const maneuverOwnerId = params.get("viewer") === "1" ? params.get("maneuverOwner") || "" : maneuverWindowId;
