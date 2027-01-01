import { useEffect, useRef } from "react";
import { dividendTick } from "./dividends";
import { tick, plan, mail, previous } from "./integration";
export function ReboundClock({ portfolio }) {
  const latest = useRef(portfolio);
  useEffect(() => {
    latest.current = portfolio;
  }, [portfolio]);
  useEffect(() => {
    const run = () => {
      void tick(latest.current).then(() => dividendTick(plan, mail, previous));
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
