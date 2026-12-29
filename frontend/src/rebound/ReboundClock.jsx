import { useEffect, useRef } from "react";
import { tick } from "./integration";
export function ReboundClock({ portfolio }) {
  const latest = useRef(portfolio);
  useEffect(() => {
    latest.current = portfolio;
  }, [portfolio]);
  useEffect(() => {
    const run = () => {
      void tick(latest.current);
    };
    const first = setTimeout(run, 12000),
      interval = setInterval(run, 45000);
    window.addEventListener("focus", run);
    return () => {
      clearTimeout(first);
      clearInterval(interval);
      window.removeEventListener("focus", run);
    };
  }, []);
  return null;
}
