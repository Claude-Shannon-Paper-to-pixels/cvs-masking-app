// The main portal shows this app inside its Upload page (an iframe). The portal
// can't see in here, so we tell it how we're doing; it then shows this app, or
// its own friendly message. Messages carry a status only, never patient data.
//   loaded             the app is running
//   ready              signed in, screen is up
//   signed-out         no valid upload session (never had one / it ended)
//   portal-unreachable this server can't reach the main portal
//   done               every document was sent
// (backend/main.py _error_page sends the same messages when /launch fails.)
export const embedded = window.parent !== window;

export function tellPortal(type) {
  if (embedded) window.parent.postMessage({ source: "medmax-masking", type }, "*");
}
