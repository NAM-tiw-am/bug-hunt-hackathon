// Hash router. Routes map a location hash to an async page renderer; the
// page container is injected so tests can drive the router with a fake.
const routes = new Map();
let container = null;
let generation = 0;

export function register(pattern, render) {
  routes.set(pattern, render);
}

export function setContainer(el) {
  container = el;
}

export function current() {
  return window.location.hash.replace(/^#/, "") || "/notes";
}

// Renderers write through this thin facade. Once a newer navigation starts,
// writes from the superseded render are dropped instead of overwriting the
// page the newer hash selected.
function viewFor(el, epoch) {
  const live = () => epoch === generation;
  return {
    set innerHTML(value) {
      if (live()) el.innerHTML = value;
    },
    get innerHTML() {
      return el.innerHTML;
    },
    querySelector(selector) {
      return live() ? el.querySelector(selector) : null;
    },
    querySelectorAll(selector) {
      return live() ? el.querySelectorAll(selector) : [];
    },
  };
}

export async function navigate() {
  const epoch = ++generation;
  const path = current();
  const [pathOnly, queryText] = path.split("?");
  const query = new URLSearchParams(queryText || "");
  for (const [pattern, render] of routes) {
    const match = matchPath(pattern, pathOnly);
    if (match) {
      if (epoch !== generation) return false;
      container.innerHTML = "";
      try {
        await render(viewFor(container, epoch), match, query);
      } catch (err) {
        if (epoch === generation) {
          container.innerHTML = `<p class="error-box">Could not load this page.</p>`;
        }
      }
      return epoch === generation;
    }
  }
  if (epoch === generation) {
    container.innerHTML = `<p class="muted">No page for ${path}</p>`;
  }
  return false;
}

function matchPath(pattern, path) {
  const patternParts = pattern.split("/").filter(Boolean);
  const pathParts = path.split("/").filter(Boolean);
  if (patternParts.length !== pathParts.length) {
    return null;
  }
  const params = {};
  for (let i = 0; i < patternParts.length; i += 1) {
    if (patternParts[i].startsWith(":")) {
      params[patternParts[i].slice(1)] = decodeURIComponent(pathParts[i]);
    } else if (patternParts[i] !== pathParts[i]) {
      return null;
    }
  }
  return params;
}

export function start() {
  window.addEventListener("hashchange", () => {
    navigate();
  });
  return navigate();
}
