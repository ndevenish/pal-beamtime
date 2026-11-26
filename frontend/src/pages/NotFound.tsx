import Typography from "@mui/material/Typography";
import { Link } from "../components/common";

export default function NotFound() {
  return (
    <>
      <Typography variant="h1" gutterBottom>
        Not found
      </Typography>
      <Link to="/">Back to the runs</Link>
    </>
  );
}
