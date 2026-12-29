const http = require("http");
const get = (host, port, path) => new Promise((resolve) => {
  const request = http.get({host, port, path, timeout: 15000}, (answer) => {
    let body = "";
    answer.on("data", (chunk) => { body += chunk; });
    answer.on("end", () => resolve([answer.statusCode, body]));
  });
  request.on("timeout", () => request.destroy(new Error("timed out")));
  request.on("error", (error) => resolve([0, String(error)]));
});
(async () => {
  const failed = [];
  const [status, body] = await get("127.0.0.1", 3000, "/api/info");
  let version = "";
  try { version = String(JSON.parse(body).version || ""); } catch (error) {}
  if (status !== 200 || !version) failed.push("/api/info answered " + (status ? "HTTP " + status : body.slice(0, 100)) + " with no version");
  let [jitsi, reason] = await get("rocketchat-oidc-jitsi", 80, "/");
  // The boot probe's network holds no alias, only the stack's service names. It
  // has no outside DNS, so a name it does not hold reads EAI_AGAIN there.
  if (!jitsi && /ENOTFOUND|EAI_AGAIN/.test(reason)) [jitsi] = await get("catena-rocketchat_jitsi-web", 80, "/");
  if (jitsi !== 200) failed.push("the Jitsi web server answered " + (jitsi ? "HTTP " + jitsi : "nothing"));
  if (failed.length) {
    console.error("the chat check failed: " + failed.join("; "));
    process.exit(1);
  }
  console.log("Rocket.Chat " + version + " answers and the Jitsi web server answers");
})();
