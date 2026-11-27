/** ANSI escape codes in job logs: SGR colours and attributes; anything
 * else is dropped. */

/** Text attributes set by ANSI SGR codes (ESC [ … m). */
export type AnsiStyle = {
  fg?: number; // 0-7, colours 30-37 (and bright 90-97)
  bg?: number; // 0-7, colours 40-47 (and bright 100-107)
  bold?: boolean;
  dim?: boolean;
  italic?: boolean;
  underline?: boolean;
};

export type AnsiSpan = { text: string; style: AnsiStyle };

// ESC [ params final-byte: any CSI sequence. Only SGR (`m`) changes the
// style; the rest (cursor moves, erase line, …) are dropped. Other lone
// escapes (ESC plus one character) are dropped too.
// eslint-disable-next-line no-control-regex
const ESCAPE = /\x1b\[([0-9;?]*)([@-~])|\x1b[@-Z\\-_]?/g;

function apply(style: AnsiStyle, params: string): AnsiStyle {
  const codes = params === "" ? [0] : params.split(";").map((p) => Number(p || 0));
  let s = { ...style };
  for (let i = 0; i < codes.length; i++) {
    const c = codes[i];
    if (c === 0) s = {};
    else if (c === 1) s.bold = true;
    else if (c === 2) s.dim = true;
    else if (c === 3) s.italic = true;
    else if (c === 4) s.underline = true;
    else if (c === 22) {
      delete s.bold;
      delete s.dim;
    } else if (c === 23) delete s.italic;
    else if (c === 24) delete s.underline;
    else if (c >= 30 && c <= 37) s.fg = c - 30;
    else if (c >= 90 && c <= 97) s.fg = c - 90;
    else if (c === 39) delete s.fg;
    else if (c >= 40 && c <= 47) s.bg = c - 40;
    else if (c >= 100 && c <= 107) s.bg = c - 100;
    else if (c === 49) delete s.bg;
    // 256-colour and RGB forms: skip their arguments
    else if (c === 38 || c === 48) i += codes[i + 1] === 5 ? 2 : codes[i + 1] === 2 ? 4 : 0;
  }
  return s;
}

/** Split text into runs of one style, starting from `start`; also returns
 * the style at the end, to carry into the text that follows. */
export function parseAnsi(
  text: string,
  start: AnsiStyle = {},
): { spans: AnsiSpan[]; end: AnsiStyle } {
  const spans: AnsiSpan[] = [];
  let style = start;
  let last = 0;
  for (const m of text.matchAll(ESCAPE)) {
    if (m.index > last) spans.push({ text: text.slice(last, m.index), style });
    if (m[2] === "m") style = apply(style, m[1]);
    last = m.index + m[0].length;
  }
  if (last < text.length) spans.push({ text: text.slice(last), style });
  return { spans, end: style };
}

/** Each text's spans, the style carrying on from one text to the next. */
export function parseAnsiTexts(texts: string[]): AnsiSpan[][] {
  let style: AnsiStyle = {};
  return texts.map((text) => {
    const { spans, end } = parseAnsi(text, style);
    style = end;
    return spans;
  });
}
