import Box from "@mui/material/Box";
import Tab from "@mui/material/Tab";
import Tabs from "@mui/material/Tabs";
import { NavLink, Outlet, useLocation } from "react-router";

const TABS = [
  ["/config", "Overview"],
  ["/config/samples", "Samples"],
  ["/config/datasets", "Datasets"],
  ["/config/ranges/geometry", "Geometry"],
  ["/config/ranges/mask", "Mask"],
  ["/config/ranges/distance", "Distance"],
  ["/config/ranges/xes_calibration", "XES calibration"],
  ["/config/approaches", "Approaches"],
  ["/config/raw", "Raw YAML"],
  ["/config/history", "History"],
];

export default function ConfigLayout() {
  const { pathname } = useLocation();
  const current = TABS.find(([to]) => to === pathname.replace(/\/$/, ""))?.[0] ?? false;
  return (
    <>
      <Box sx={{ borderBottom: 1, borderColor: "divider", mb: 2 }}>
        <Tabs value={current} variant="scrollable" scrollButtons="auto">
          {TABS.map(([to, label]) => (
            <Tab key={to} value={to} label={label} component={NavLink} to={to} end />
          ))}
        </Tabs>
      </Box>
      <Outlet />
    </>
  );
}
