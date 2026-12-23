// The app with a line above it that says it is a demo, a thank you after the first run, and the message a switched-off button opens.
import { useEffect, useState, type ReactNode } from "react";
import { App } from "../App";
import { Button, Dialog } from "../ui";
import { Notes } from "./Notes";

const GITHUB = "https://github.com/creatop-gtm/listmason";
const MARK = "M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z";
/** Before the launch, OUT says when: the build sets it, and nothing then points at GitHub. */
const OUT = import.meta.env.VITE_OUT as string | undefined;
/** The banner always goes to the website, before and after the launch. */
const Site = ({ children }: { children: string }) => <a className="demo-install" href="https://listmason.dev/">{children}</a>;
const Install = ({ children }: { children: string }) => <a className="demo-install" href={GITHUB} target="_blank" rel="noopener"><svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d={MARK} /></svg>{children}</a>;

export function Demo() {
  const [note, setNote] = useState<"off" | "ran" | null>(null);
  useEffect(() => {
    const off = () => setNote("off");
    // The filled table is seen first, and a window somebody has open is never covered. Once a visit.
    let timer = 0;
    const thank = () => { timer = window.setTimeout(() => (document.querySelector("[role=dialog]") ? thank() : setNote("ran")), 2500); };
    window.addEventListener("listmason:off", off);
    window.addEventListener("listmason:ran", thank, { once: true });
    return () => { clearTimeout(timer); window.removeEventListener("listmason:off", off); window.removeEventListener("listmason:ran", thank); };
  }, []);
  const close = () => setNote(null);
  const message = (title: string, text: ReactNode) => <Dialog title={title} onClose={close}>
    <p>{text}</p>
    <p className="hint">It is free and open source, and it runs on your own computer.</p>
    <div className="dfoot"><Button size="sm" onClick={close}>Keep looking</Button>{OUT ? <Site>See what it does</Site> : <Install>Install ListMason</Install>}</div>
  </Dialog>;
  const own = OUT ? `ListMason is out on ${OUT}, and then you can run it on your own list.` : "Install ListMason to run it on your own list.";
  return (
    <div className="demo">
      <div className="demo-bar" role="note"><b>Demo with made-up data</b><span>Run it, approve, reject, and rewrite anything. Nothing is spent, and a reload starts it again.</span><Site>{OUT ? `Out ${OUT}` : "See what it does"}</Site></div>
      <App />
      <Notes />
      {note === "ran" && message("Thanks for trying a run", <>And for checking out ListMason. This one played back saved answers for made-up companies. {own}</>)}
      {note === "off" && message("Switched off in the demo", <>This part needs your own copy. {own}</>)}
    </div>
  );
}
