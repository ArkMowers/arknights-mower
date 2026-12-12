// The relay bootstrap supplies immutable URLs for the selected build.
// Without it the backend serves public files from the site root, so a relative name such as
// avatar/x.webp becomes /avatar/x.webp; otherwise a page at /tasks/workshop would request
// /tasks/avatar/x.webp and receive a 404.
export function publicAsset(path, localPath = path) {
  const files = globalThis.window?.__MOWER_PUBLIC_ASSETS__
  const local = fromRoot(localPath)
  if (!files) return local
  const key = path.startsWith('/') ? path : '/' + path
  if (Object.hasOwn(files, key)) return files[key]
  try {
    return files[decodeURIComponent(key)] ?? local
  } catch {
    return local
  }
}

function fromRoot(path) {
  return /^(?:[a-z][a-z\d+.-]*:|\/)/i.test(path) ? path : '/' + path
}
