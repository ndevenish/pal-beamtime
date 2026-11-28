import { keyframes } from "@emotion/react";
import Box from "@mui/material/Box";
import { useState } from "react";
import { useWho } from "../who";

/** A birthday greeting for whoever's name is in the header, on their birthday from 6am. */
const BIRTHDAYS: Record<string, { month: number; day: number }> = {
  pierre: { month: 11, day: 29 },
};

function isBirthday(name: string, now = new Date()): boolean {
  const b = BIRTHDAYS[name.toLowerCase()];
  return Boolean(
    b && now.getMonth() + 1 === b.month && now.getDate() === b.day && now.getHours() >= 6,
  );
}

const COLOURS = ["#e53935", "#fb8c00", "#fdd835", "#43a047", "#1e88e5", "#8e24aa", "#ec407a"];
const EDGE = 64; // px of each side that the confetti falls in
const PIECES = 26; // per side

const fall = keyframes`
  from { transform: translate3d(0, -5vh, 0) rotate(0deg) rotateX(0deg); }
  to { transform: translate3d(var(--sway), 105vh, 0) rotate(var(--spin)) rotateX(720deg); }
`;

const shimmer = keyframes`
  from { background-position: 0% 50%; }
  to { background-position: 200% 50%; }
`;

interface Piece {
  left: number;
  width: number;
  height: number;
  colour: string;
  duration: number;
  delay: number;
  sway: number;
  spin: number;
  round: boolean;
}

function makePieces(): Piece[] {
  return Array.from({ length: PIECES }, () => {
    const width = 5 + Math.random() * 5;
    const round = Math.random() < 0.25;
    const duration = 5 + Math.random() * 6;
    return {
      left: Math.random() * (EDGE - 10),
      width,
      height: round ? width : width * (1.6 + Math.random()),
      colour: COLOURS[Math.floor(Math.random() * COLOURS.length)],
      duration,
      delay: -Math.random() * duration, // already mid-fall on load
      sway: (Math.random() - 0.5) * 40,
      spin: (Math.random() < 0.5 ? -1 : 1) * (360 + Math.random() * 720),
      round,
    };
  });
}

function ConfettiEdge({ side }: { side: "left" | "right" }) {
  const [pieces] = useState(makePieces);
  return (
    <Box
      aria-hidden
      sx={{
        position: "fixed",
        top: 0,
        bottom: 0,
        [side]: 0,
        width: EDGE,
        overflow: "hidden",
        pointerEvents: "none",
        zIndex: (t) => t.zIndex.appBar + 1,
        "@media (prefers-reduced-motion: reduce)": { display: "none" },
      }}
    >
      {pieces.map((p, i) => (
        <Box
          key={i}
          style={
            {
              left: p.left,
              width: p.width,
              height: p.height,
              background: p.colour,
              borderRadius: p.round ? "50%" : 1,
              animationDuration: `${p.duration}s`,
              animationDelay: `${p.delay}s`,
              "--sway": `${p.sway}px`,
              "--spin": `${p.spin}deg`,
            } as React.CSSProperties
          }
          sx={{
            position: "absolute",
            top: 0,
            opacity: 0.85,
            // A template string, as sx can't take the keyframes object itself;
            // the inline duration and delay above override the shorthand's
            animation: `${fall} 8s linear infinite`,
          }}
        />
      ))}
    </Box>
  );
}

export default function Birthday() {
  const { who } = useWho();
  const name = who.trim();
  if (!isBirthday(name)) return null;
  return (
    <>
      <Box
        role="banner"
        sx={{
          py: 1.5,
          px: `${EDGE + 8}px`,
          textAlign: "center",
          background:
            "linear-gradient(90deg, #fff1f5 0%, #fff8e1 25%, #e8f5e9 50%, #e3f2fd 75%, #f3e5f5 100%)",
          borderBottom: 1,
          borderColor: "divider",
        }}
      >
        <Box
          component="span"
          sx={{
            fontFamily: '"Brush Script MT", "Segoe Script", "Lucida Handwriting", cursive',
            fontSize: { xs: "2rem", md: "2.75rem" },
            fontWeight: 700,
            lineHeight: 1.2,
            letterSpacing: "0.02em",
            backgroundImage:
              "linear-gradient(90deg, #e53935, #fb8c00, #fdd835, #43a047, #1e88e5, #8e24aa, #e53935)",
            backgroundSize: "200% 100%",
            backgroundClip: "text",
            WebkitBackgroundClip: "text",
            color: "transparent",
            animation: `${shimmer} 6s linear infinite`,
            "@media (prefers-reduced-motion: reduce)": { animation: "none" },
          }}
        >
          Happy Birthday, {name}!
        </Box>
        <Box
          component="span"
          aria-hidden
          sx={{ fontSize: { xs: "1.6rem", md: "2.2rem" }, ml: 1.5 }}
        >
          🎂🎉
        </Box>
      </Box>
      <ConfettiEdge side="left" />
      <ConfettiEdge side="right" />
    </>
  );
}
