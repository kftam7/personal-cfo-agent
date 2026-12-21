// Calls the generated identity helper. Do not verify tokens here.
import { createInterface } from "node:readline";
import { getIdentity } from "./identity.js";

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });

for await (const line of lines) {
  if (!line.trim()) continue;
  let payload;
  try {
    const headers = JSON.parse(line);
    const identity = await getIdentity({ headers });
    if (!identity.verified) {
      payload = { verified: false, reason: identity.reason || "unverified" };
    } else {
      payload = { verified: true, sub: identity.sub, kind: identity.kind };
    }
  } catch {
    payload = { verified: false, reason: "identity_check_failed" };
  }
  process.stdout.write(JSON.stringify(payload) + "\n");
}
