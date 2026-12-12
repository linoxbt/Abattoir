import { useEffect, useState } from "react";
import { useAudit } from "./useAudit";
import Start from "./screens/Start";
import Live from "./screens/Live";
import Findings from "./screens/Findings";
import Trace from "./screens/Trace";

// Hash routes keep every screen linkable and reload-safe without server-side routing:
//   #/                         S1 start
//   #/audit/<id>               S2 live audit
//   #/audit/<id>/findings      S3 findings
//   #/audit/<id>/finding/<fid> S4 trace and fix
type Route =
  | { screen: "start" }
  | { screen: "live"; id: string }
  | { screen: "findings"; id: string }
  | { screen: "trace"; id: string; fid: string };

function decode(part: string): string {
  try {
    return decodeURIComponent(part);
  } catch {
    return part; // a malformed %-escape: keep the raw text; the server answers "not found"
  }
}

function parse(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (parts[0] === "audit" && parts[1]) {
    if (parts[2] === "finding" && parts[3]) return { screen: "trace", id: decode(parts[1]), fid: decode(parts[3]) };
    if (parts[2] === "findings") return { screen: "findings", id: decode(parts[1]) };
    return { screen: "live", id: decode(parts[1]) };
  }
  return { screen: "start" };
}

export function go(path: string) {
  window.location.hash = path;
}

export default function App() {
  const [route, setRoute] = useState<Route>(() => parse(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);

  const id = route.screen === "start" ? null : route.id;
  const view = useAudit(id);

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [route.screen]);

  switch (route.screen) {
    case "start":
      return <Start />;
    case "live":
      return <Live id={route.id} view={view} />;
    case "findings":
      return <Findings id={route.id} view={view} />;
    case "trace":
      return <Trace id={route.id} fid={route.fid} view={view} />;
  }
}
