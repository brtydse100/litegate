import { useEffect, useState } from "react";

/** The typed text once typing pauses, so a search runs without a button. */
export function useSearchText(input: string, delay = 250) {
  const text = input.trim();
  const [settled, setSettled] = useState(text);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(text), delay);
    return () => clearTimeout(timer);
  }, [text, delay]);
  // Clearing the box needs no wait.
  return text && settled;
}
