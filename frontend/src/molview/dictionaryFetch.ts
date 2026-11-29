// Both viewers wait for ligand dictionaries before drawing the model. Limit
// external lookups inside the viewer iframe, including reading the response
// body. Each viewer already handles a failed lookup.
export function limitDictionaryFetches() {
  const fetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    const dictionary =
      (url.origin === "https://raw.githubusercontent.com" &&
        url.pathname.startsWith("/MonomerLibrary/monomers/")) ||
      (url.origin === "https://www.ebi.ac.uk" &&
        url.pathname.startsWith("/pdbe/static/files/pdbechem_v2/"));
    if (!dictionary) return fetch(input, init);

    const deadline = AbortSignal.timeout(3000);
    const signal = init?.signal ?? (input instanceof Request ? input.signal : null);
    return fetch(input, {
      ...init,
      signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
    });
  };
}
