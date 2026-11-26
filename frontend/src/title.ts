import { Children, type ReactNode, useEffect } from "react";

// The tab title is "<page> · pal · <visit>": the page first, so it still
// shows in a narrow tab. The layout sets the site part, each PageTitle the page.
let site = "pal";
let page = "";

function render() {
  document.title = page ? `${page} · ${site}` : site;
}

export function setSiteTitle(title: string) {
  site = title;
  render();
}

/** The text of a heading such as `Run {n}` (only its strings and numbers). */
function text(children: ReactNode): string {
  return Children.toArray(children)
    .filter((c) => typeof c === "string" || typeof c === "number")
    .join("")
    .trim();
}

/** Show this page's heading in the tab title while it is mounted. */
export function usePageTitle(children: ReactNode) {
  const title = text(children);
  useEffect(() => {
    page = title;
    render();
    return () => {
      if (page === title) {
        page = "";
        render();
      }
    };
  }, [title]);
}
