import { keyframes } from "@emotion/react";
import Box from "@mui/material/Box";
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

const shimmer = keyframes`
  from { background-position: 0% 50%; }
  to { background-position: 200% 50%; }
`;

export default function Birthday() {
  const { who } = useWho();
  const name = who.trim();
  if (!isBirthday(name)) return null;
  return (
    <Box
      role="banner"
      sx={{
        py: 1.5,
        px: 2,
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
      <Box component="span" aria-hidden sx={{ fontSize: { xs: "1.6rem", md: "2.2rem" }, ml: 1.5 }}>
        🎂🎉
      </Box>
    </Box>
  );
}
