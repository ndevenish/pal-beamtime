import Box from "@mui/material/Box";
import TextField from "@mui/material/TextField";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Schemas } from "../../api/client";
import { ErrorAlert, Loaded, PageTitle } from "../../components/common";
import { CheckButton, useConfigEdit } from "../../components/configEdit";

function Editor({ raw }: { raw: Schemas["RawConfig"] }) {
  const [text, setText] = useState(raw.text);
  const [message, setMessage] = useState("");
  const edit = useConfigEdit(() => setMessage(""));
  return (
    <>
      <Box
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          edit.check(() =>
            call(
              client.POST("/api/config/raw/preview", {
                body: { base_hash: raw.base_hash, text, message },
              }),
            ),
          );
        }}
      >
        <ErrorAlert error={edit.error} title="Not saved." />
        <TextField
          multiline
          fullWidth
          minRows={30}
          value={text}
          onChange={(e) => setText(e.target.value)}
          slotProps={{
            htmlInput: { spellCheck: false, style: { fontFamily: "monospace", fontSize: 12 } },
          }}
        />
        <Box sx={{ display: "flex", gap: 1, mt: 1.5 }}>
          <TextField
            label="Description"
            placeholder="What changed"
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            sx={{ width: 420 }}
          />
          <CheckButton disabled={edit.checking} />
        </Box>
      </Box>
      {edit.dialog}
    </>
  );
}

export default function Raw() {
  const raw = useQuery({
    queryKey: ["config", "raw"],
    queryFn: () => call(client.GET("/api/config/raw")),
    // Don't replace what someone is typing: a changed file is caught on Check
    refetchOnWindowFocus: false,
    meta: { live: false },
  });
  return (
    <Loaded query={raw}>
      {(r) => (
        <>
          <PageTitle
            sub={`The whole of ${r.source ?? "the config file"}. You'll see the change and its effect before anything is saved.`}
          >
            Edit the config file
          </PageTitle>
          <Editor key={r.base_hash} raw={r} />
        </>
      )}
    </Loaded>
  );
}
