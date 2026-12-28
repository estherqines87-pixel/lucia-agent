# How to get the source code (Lucia open-source edition)

## Lucia itself

- Repository: https://github.com/estherqines87-pixel/lucia-agent
- Licence: AGPL-3.0-only. The full text is in LICENSE in the repository.
- If you modify the code and let others use it over a network, section 13 of the AGPL requires you to offer those users the source of **your modified version**. Please change the link on the "Open-source licenses" page to your own repository.

## Third-party GPL / LGPL components

This repository **publishes source code only. It does not publish compiled programs, installers or container images.** When you build it, your machine downloads these components directly from their official sources:

| Component | Where to find source addresses, versions and checksums |
|---|---|
| FFmpeg and the codec libraries it uses | `deploy/render/sources.lock` |
| LibreDWG | the libredwg stage in `Dockerfile` |
| System packages (bash, coreutils, ExifTool, LibreOffice and others) | official Debian and Alpine source archives: <https://sources.debian.org>, <https://git.alpinelinux.org> |
| Python and frontend dependencies | the versions listed in `deps/*.lock` and `frontend/package-lock.json` |

The complete list is in the open-source notices.

## If you give built images or installers to others

You are then the distributor, and the GPL / LGPL duty to provide the corresponding source is yours, for example by including the source or a written offer valid for at least three years.

## If you cannot find a component's source

Write to aiden0225richaiden@gmail.com and we will help you find the official source.

## Contact

- Copyright holder: Aiden Xinyi Li
- E-mail: aiden0225richaiden@gmail.com
