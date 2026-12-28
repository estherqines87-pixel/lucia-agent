# Lucia Open-Source Component Notices

Inventory date

This product includes third-party open-source components, each governed by its own licence; the source code of Lucia itself is licensed under AGPL-3.0-only, and distributing a component with this product does not change its licence. Complete corresponding source code for components licensed under the GNU GPL / LGPL can be obtained as described in the GPL Written Offer.

## 1. Summary

| Deliverable | Arch | Components | With obligations | Legal review |
|---|---|---|---|---|
| Main image (lucia-agent) | amd64/arm64 | 393 | 151 | — |
| Recognition image (lucia-kbvision) | amd64/arm64 | 590 | 273 | — |
| Render container (lucia-render, optional) | amd64/arm64 | 119 | 82 | — |
| Render container, AMD graphics edition (lucia-render, optional) | amd64 | 142 | 86 | — |
| Compute environment (lucia-compute) | amd64/arm64 | 165 | 80 | — |
| Third-party programs shipped in the installation kit | amd64 | 52 | 21 | — |
| Desktop app and web front end | all | 127 | 38 | — |

non-open-source or restricted licence; 🟠 = GPL code loaded inside our service process. Both are under legal review; the markers are not conclusions.

## 2. Components with obligations

Obligations by licence class:

- **Attribution (CC BY)**: Credit the author, link the licence, indicate changes
- **Font licence (OFL etc.)**: Ship copyright and licence with the font; the font may not be sold by itself
- **Artistic Licence**: Include the licence; modified versions must be marked and renamed
- **Weak copyleft (LGPL / MPL etc.)**: Include the licence; provide the component's corresponding source (with it or by written offer); allow users to replace the library; do not prohibit reverse engineering for debugging such modifications (LGPL); publish modified MPL files
- **Strong copyleft (GPL)**: Include the licence; provide complete corresponding source (with the binary, or by a written offer valid for at least 3 years to any third party); impose no further restrictions; mark modifications
- **Proprietary, redistributable under conditions**: Follow the vendor licence's redistribution terms: include the licence, no stand-alone redistribution, no reverse engineering (per the licence text)
- **High-risk licence (legal review required)**: Non-open-source or restricted licence; legal review required before distribution

Debian / Alpine packages are classified by the **strictest** licence among the copyright-file paragraphs that cover binaries (not file by file), so the classification is conservative; we offer source for all of these packages (see the Written Offer).

### Main image (lucia-agent)

| Name | Version | Licence | How we use it | Notes |
|---|---|---|---|---|
| FFmpeg（自编） | 9.0.2 | GPL-2.0-or-later | Separate process (invoked as a command-line subprocess; not linked with our code) | gpl build; ffmpeg / ffprobe are run by the main service as sandboxed subprocesses (env scrub / seccomp; transcription, video rendering, media probing, image decoding); source shipped in the image under /opt/lucia-ffmpeg/share/lucia-render/source/ |
| ExifTool BZZ.pm（DjVu 解压模块） | 13.25+dfsg-1 | GPL-1.0-or-later | Separate process (invoked as a command-line subprocess; not linked with our code) | per the Debian copyright file this file is GPL-1+ only (not Artistic); this product does not read DjVu; shipped unmodified (the Perl module is its own source) |
| ExifTool Geolocation.dat（GeoNames 数据） | 13.25+dfsg-1 | CC-BY-4.0 | Data, font or image files | place-name data from GeoNames (www.geonames.org), CC BY 4.0, attribution required |
| fonts-dejavu-core | 2.37-8 | bitstream-vera | Data, font or image files | font files |
| fonts-dejavu-mono | 2.37-8 | bitstream-vera | Data, font or image files | font files |
| libimage-exiftool-perl | 13.25+dfsg-1 | Artistic or GPL-1+ AND GPL-1+ AND CC-BY-4.0 | Separate process (invoked as a command-line subprocess; not linked with our code) | exiftool is run by us as a subprocess to read camera-maker metadata (unmodified) |
| libperl5.40 | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more | Separate process (invoked as a command-line subprocess; not linked with our code) | Perl runtime for ExifTool |
| libx264-164 | 2:0.164.3108+git31e19f9-2+b1 | GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ and 4 more | Dynamic linking (loaded at run time by its host program) | loaded by ffmpeg's libavcodec (H.264 / HEVC software encoding) |
| libx265-215 | 4.1-2 | GPL-2+ AND LGPL-2.1+ AND Expat and 1 more | Dynamic linking (loaded at run time by its host program) | loaded by ffmpeg's libavcodec (H.264 / HEVC software encoding) |
| perl | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more | Separate process (invoked as a command-line subprocess; not linked with our code) | Perl runtime for ExifTool |
| perl-base | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more | Separate process (invoked as a command-line subprocess; not linked with our code) | Perl runtime for ExifTool |
| perl-modules-5.40 | 5.40.1-6+deb13u1 | DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more | Separate process (invoked as a command-line subprocess; not linked with our code) | Perl runtime for ExifTool |
| certifi | 2026.10.23 | MPL-2.0 | In-process import (Python package loaded inside our service process) | — |
| enum-tools | 0.13.0 | LGPL-3.0-or-later | In-process import (Python package loaded inside our service process) | — |
| psycopg | 3.3.4 | LGPL-3.0-only | In-process import (Python package loaded inside our service process) | psycopg: database driver, imported in-process |
| psycopg-binary | 3.3.4 | LGPL-3.0-only | In-process import (Python package loaded inside our service process) | psycopg binary wheel: database driver, imported in-process, bundles libpq etc. |
| pyphen | 0.17.2 | GNU General Public License v2 or later (GPLv2+) OR GNU Lesser General Public License v2 or later (LGPLv2+) OR Mozilla Public License 1.1 (MPL 1.1) | In-process import (Python package loaded inside our service process) | — |
| tqdm | 4.67.3 | MPL-2.0 AND MIT | In-process import (Python package loaded inside our service process) | — |
| alsa-lib ← av | so.2.0.0 | LGPL-2.1-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libasound-c7818c60.so.2.0.0) |
| FFmpeg libavcodec ← av | so.62.28.102 | LGPL-3.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libavcodec-5e6b81c2.so.62.28.102); this FFmpeg build enables libx264, libx265 (GPL libraries) |
| FFmpeg libavdevice ← av | so.62.3.102 | LGPL-2.1-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libavdevice-d91b4e17.so.62.3.102) |
| FFmpeg libavfilter ← av | so.11.14.102 | LGPL-2.1-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libavfilter-b5da520e.so.11.14.102) |
| FFmpeg libavformat ← av | so.62.12.102 | LGPL-2.1-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libavformat-4639def2.so.62.12.102) |
| FFmpeg libavutil ← av | so.60.26.102 | LGPL-3.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libavutil-5809ad29.so.60.26.102); this FFmpeg build enables libx264, libx265 (GPL libraries) |
| FFmpeg libswresample ← av | so.6.3.102 | LGPL-2.1-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libswresample-f0bc92fc.so.6.3.102) |
| FFmpeg libswscale ← av | so.9.5.102 | LGPL-2.1-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libswscale-88e9f973.so.9.5.102) |
| GCC Fortran runtime (libgfortran) ← numpy | so.5.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package numpy (libgfortran-83c28eba-468e71e5.so.5.0.0) |
| GCC libquadmath ← numpy [amd64] | so.0.0.0 | LGPL-2.1-or-later | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package numpy (libquadmath-2284e583-a9307bba.so.0.0.0) |
| GCC OpenMP runtime (libgomp) ← ctranslate2 | so.1.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package ctranslate2 (libgomp-e985bcbb.so.1.0.0) |
| GCC OpenMP runtime (libgomp) ← rawpy | so.1.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package rawpy (libgomp-e985bcbb.so.1.0.0) |
| GMP ← av | so.10.5.0 | LGPL-3.0-or-later OR GPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libgmp-8c6c054f.so.10.5.0) |
| GnuTLS ← av | so.30.42.0 | LGPL-2.1-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libgnutls-71454fd1.so.30.42.0) |
| keyutils ← psycopg_binary [amd64] | so.1.5 | LGPL-2.1-or-later | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package psycopg_binary (libkeyutils-dfe70bd6.so.1.5) |
| keyutils ← psycopg_binary [arm64] | so.1.6 | LGPL-2.1-or-later | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package psycopg_binary (libkeyutils-fe6e95a9.so.1.6) |
| LAME ← av | so.0.0.0 | LGPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libmp3lame-8f9e436f.so.0.0.0) |
| libde265 ← pillow_heif | so.0.2.3 | LGPL-3.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package pillow_heif (libde265-91206b2b.so.0.2.3) |
| libheif ← pillow_heif | so.1.23.6 | LGPL-3.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package pillow_heif (libheif-e72ea93c.so.1.23.6) |
| libunistring ← av | so.5.2.1 | LGPL-3.0-or-later OR GPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libunistring-09f6121d.so.5.2.1) |
| libxcrypt ← psycopg_binary [amd64] | so.1 | LGPL-2.1-or-later | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package psycopg_binary (libcrypt-13f4f5d0.so.1) |
| libxcrypt ← psycopg_binary [arm64] | so.1.1.0 | LGPL-2.1-or-later | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package psycopg_binary (libcrypt-258f54d5.so.1.1.0) |
| Nettle ← av | so.8.11 | LGPL-3.0-or-later OR GPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libnettle-71a806b4.so.8.11) |
| Nettle (hogweed) ← av | so.6.11 | LGPL-3.0-or-later OR GPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libhogweed-006f41d4.so.6.11) |
| x264 ← av | so.165 | GPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libx264-d6533a8d.so.165) |
| x265 ← av | so.216 | GPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package av (libx265-f5385bb8.so.216) |
| x265 ← pillow_heif | so.217 | GPL-2.0-or-later | Dynamically linked only into the separate media-decoding helper process (loaded with its Python package; never loaded into our service processes) | shipped inside the binary wheel of the Python package pillow_heif (libx265-4883ecb5.so.217) |

Operating-system packages (106, all unmodified distribution packages):

| Package | Version | Licence |
|---|---|---|
| adduser | 3.152 | GPL-2+ |
| apt | 3.0.4 | GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more |
| base-files | 13.8+deb13u8 | GPL-2+ AND verbatim |
| base-passwd | 3.6.7 | GPL-2 AND public-domain |
| bash | 5.2.37-2+b10 | GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like and 1 more |
| bsdutils | 1:2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| ca-certificates | 20250419+deb13u1 | GPL-2+ AND MPL-2.0 |
| coreutils | 9.7-3 | GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC |
| dash | 0.5.12-12 | BSD-3-Clause AND public-domain AND GPL-2+ |
| debian-archive-keyring | 2025.1 | GPL? |
| debianutils | 5.23.2 | GPL-2+ AND public-domain AND SMAIL-GPL |
| diffutils | 1:3.10-4 | GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 5 more |
| dpkg | 1.22.22 | GPL-2+ AND public-domain-s-s-d |
| findutils | 4.10.0-3 | GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ and 12 more |
| gcc-14-base | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? and 4 more |
| grep [amd64] | 3.11-4 | GPL-3+ |
| grep [arm64] | 3.11-4+b1 | GPL-3+ |
| gzip | 1.13-1+deb13u1 | GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages |
| hostname | 3.25 | GPL-2 |
| init-system-helpers | 1.69~deb13u1 | BSD-3-clause AND GPL-2+ |
| libacl1 | 2.3.2-2+b1 | GPL-2+ AND LGPL-2+ |
| libapt-pkg7.0 | 3.0.4 | GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more |
| libatomic1 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? and 4 more |
| libattr1 | 1:2.5.2-3 | GPL-2+ AND LGPL-2+ |
| libaudit-common | 1:4.0.2-2+deb13u1 | GPL-2 AND LGPL-2.1 |
| libaudit1 | 1:4.0.2-2+deb13u1 | GPL-2 AND LGPL-2.1 |
| libblkid1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| libc-bin | 2.41-12+deb13u5 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libc6 | 2.41-12+deb13u5 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libcairo2 | 1.18.4-1+b1 | MPL? AND MIT-like? |
| libcap-ng0 | 0.8.5-4+b1 | LGPL-2.1+ AND GPL-2+ |
| libcom-err2 | 1.47.2-3+b12 | GPL-2 AND LGPL-2 AND Expat and 7 more |
| libcrypt1 | 1:4.4.38-1 | LGPL? AND public-domain? |
| libdatrie1 | 0.2.13-3+b1 | LGPL-2.1+ |
| libdb5.3t64 | 5.3.28+dfsg2-9 | GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause and 5 more |
| libffi8 | 3.4.8-2 | GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ and 2 more |
| libfreetype6 | 2.13.3+dfsg-1+deb13u2 | GPL-3+ AND GPL-2+ AND FTL and 10 more |
| libfribidi0 | 1.0.16-1 | LGPL-2.1+ |
| libgcc-s1 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? and 4 more |
| libgdbm-compat4t64 | 1.24-2 | GPL-3+ |
| libgdbm6t64 | 1.24-2 | GPL-3+ |
| libglib2.0-0t64 | 2.84.4-3~deb13u5 | GPL-2+ AND LGPL-2.1+ AND LGPL-2+ and 11 more |
| libgmp10 | 2:6.3.0+dfsg-3 | GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception |
| libgnutls30t64 | 3.8.9-3+deb13u4 | GPL? AND LGPL? AND Apache-2.0? and 4 more |
| libgomp1 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? and 4 more |
| libgraphite2-3 | -2+deb13u1 | LGPL-2.1+ or MPL-1.1 or GPL-2+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or MPL-1.1 and 1 more |
| libgssapi-krb5-2 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? and 1 more |
| libharfbuzz0b | 10.2.0-1+deb13u1 | OFL-1.1 AND MIT AND Unicode and 2 more |
| libhogweed6t64 | 3.10.1-1 | GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more |
| libidn2-0 | 2.3.8-2 | GPL-3+ AND LGPL-3+ or GPL-2+ AND Unicode |
| libjbig0 | 2.1-6.1+b2 | GPL-2+ |
| libk5crypto3 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? and 1 more |
| libkeyutils1 | 1.6.3-6 | GPL-2+ AND LGPL-2+ |
| libkrb5-3 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? and 1 more |
| libkrb5support0 | 1.21.3-5+deb13u1 | GPL? AND MIT? AND MIT-like? and 1 more |
| liblastlog2-2 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| liblcms2-2 | 2.16-2+deb13u2 | MIT AND GPL-3 AND IJG |
| libldap2 | 2.6.10+dfsg-1 | GPL-2+ AND OpenLDAP-2.8 AND OpenLDAP-2.8 and UMich and F5 and 13 more |
| liblz4-1 | 1.10.0-4 | GPL-2+ AND BSD-2-clause |
| liblzma5 | 5.8.1-1+deb13u2 | GPL-2+ AND LGPL-2.1+ AND 0BSD and 5 more |
| libmount1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| libmp3lame0 | 3.100-6+b3 | GPL-1+ AND LGPL-2+ AND LGPL-2.1+ and 2 more |
| libnettle8t64 | 3.10.1-1 | GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more |
| libnuma1 | 2.0.19-1 | LGPL? AND GPL? |
| libp11-kit0 | 0.25.5-3 | GPL-2+ with Autoconf-data exception AND BSD-3-clause AND FSFULLR and 4 more |
| libpam-modules | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more |
| libpam-modules-bin | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more |
| libpam-runtime | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more |
| libpam0g | 1.7.0-5 | GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more |
| libpango-1.0-0 | 1.56.3-1 | LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more |
| libpangocairo-1.0-0 | 1.56.3-1 | LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more |
| libpangoft2-1.0-0 | 1.56.3-1 | LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more |
| libreadline8t64 | 8.2-6 | GPL-3+ AND ISC-no-attribution |
| librtmp1 | 2.4+20151223.gitfa8646d.1-2+b5 | LGPL? AND GPL? |
| libseccomp2 | 2.6.0-2 | LGPL-2.1 |
| libselinux1 | 3.8.1-1 | public-domain AND GPL-2 |
| libsemanage-common | 3.8.1-1 | LGPL-2.1+ |
| libsemanage2 | 3.8.1-1 | LGPL-2.1+ |
| libsepol2 | 3.8.1-1 | LGPL-2.1+ |
| libsmartcols1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| libsoxr0 | 0.1.3-4+b2 | LGPL-2.1+ AND permissive1 AND permissive2 and 1 more |
| libssl3t64 | 3.5.9-1~deb13u1 | Apache-2.0 AND Artistic or GPL-1+ |
| libstdc++6 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? and 4 more |
| libsvtav1enc2 | 2.3.0+dfsg-1 | LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause and 3 more |
| libsystemd0 | 257.13-1~deb13u1 | GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more |
| libtasn1-6 | 4.20.0-2+deb13u1 | LGPL? AND GPL? |
| libthai-data | 0.1.29-2 | LGPL-2.1+ |
| libthai0 | 0.1.29-2+b1 | LGPL-2.1+ |
| libudev1 | 257.13-1~deb13u1 | GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more |
| libunistring5 | 1.3-2 | GPL-3+ AND LGPL-3+ AND LGPL-2+ and 4 more |
| libuuid1 | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| libxxhash0 | 0.8.3-2 | BSD-2-clause AND GPL-2+ |
| login | 1:4.16.0-2+really2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| login.defs | 1:4.17.4-2 | BSD-3-clause AND GPL-2+ |
| mawk | 1.3.4.20250131-1 | GPL-2.0-only AND CC-BY-3.0 |
| mount | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |
| netbase | 6.5 | GPL-2 |
| openssl | 3.5.9-1~deb13u1 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.9-1~deb13u1 | Apache-2.0 AND Artistic or GPL-1+ |
| passwd | 1:4.17.4-2 | BSD-3-clause AND GPL-2+ |
| readline-common | 8.2-6 | GPL-3+ AND ISC-no-attribution |
| sed | 4.9-2+deb13u1 | GPL-3+ AND GPL-3+ and ISC |
| sqv | -3+b2 | LGPL-2.0-or-later |
| sysvinit-utils | 3.14-4 | GPL-2.0+ AND GPL-3.0 AND GPL-2.0 |
| tar | 1.35+dfsg-3.1 | GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+ |
| util-linux | 2.41.5-0+deb13u1 | GPL-2+ AND GPL-2 AND GPL-3+ and 11 more |

### Recognition image (lucia-kbvision)

| Name | Version | Licence | How we use it | Notes |
|---|---|---|---|---|
| GNU LibreDWG（dwg2dxf·自编） | 0.14 | GPL-3.0-or-later | Separate process (invoked as a command-line subprocess; not linked with our code) | DWG-to-DXF conversion: dwg2dxf is run as a one-off subprocess inside the isolated recognition container (time and memory limited; upstream source unmodified); source shipped in the image under /opt/libredwg/share/source/ |
| Chromium headless shell（Playwright） | 148.0.7778.96 | BSD-3-Clause AND LGPL-2.1-or-later | Separate process (invoked as a command-line subprocess; not linked with our code) | offline rendering of web / animated résumés, run as a separate process in the isolated recognition container; Chromium is BSD-3-Clause and contains LGPL and other third-party components |
| Playwright FFmpeg 构建 | r1011 | LGPL-2.1-or-later | Separate process (invoked as a command-line subprocess; not linked with our code) | shipped with Playwright (screen recording; not used by this product); COPYING.LGPLv2.1 included |
| fonts-freefont-ttf | 20211204+svn4273-2 | GPL-3+ AND GPL-3+ with Special Font Exception | Data, font or image files | font files |
| fonts-ipafont-gothic | 00303-23 | IPA-1 | Data, font or image files | font files |
| fonts-liberation | 1:2.1.5-3 | SIL-OFL-1.1 | Data, font or image files | font files |
| fonts-opensymbol | 4:102.12+LibO25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Data, font or image files | font files |
| fonts-tlwg-loma-otf | 1:0.7.3-1 | GPL-2+ AND GPL-2+ with Font exception AND LPPL and 1 more | Data, font or image files | font files |
| fonts-unifont | 1:15.1.01-1 | GPL-2+ | Data, font or image files | font files |
| fonts-wqy-zenhei | 0.9.45-8 | GPL? | Data, font or image files | font files |
| libreoffice-base-core | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-calc-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-common | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-core-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-draw-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-impress-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-style-colibre | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-uiconfig-calc | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-uiconfig-common | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-uiconfig-draw | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-uiconfig-impress | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| libreoffice-writer-nogui | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more | Separate process (invoked as a command-line subprocess; not linked with our code) | soffice is run as a subprocess inside the isolated recognition container (legacy document conversion) |
| cuda-bindings [amd64] | 12.9.4 | LicenseRef-NVIDIA-SOFTWARE-LICENSE | In-process import (Python package loaded inside our service process) | — |
| nvidia-cublas-cu12 [amd64] | 12.8.4.1 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cuda-cupti-cu12 [amd64] | 12.8.90 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cuda-nvrtc-cu12 [amd64] | 12.8.93 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cuda-runtime-cu12 [amd64] | 12.8.90 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cudnn-cu12 [amd64] | 9.10.2.21 | LicenseRef-NVIDIA-Proprietary | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cufft-cu12 [amd64] | 11.3.3.83 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cufile-cu12 [amd64] | 1.13.1.3 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-curand-cu12 [amd64] | 10.3.9.90 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cusolver-cu12 [amd64] | 11.7.3.90 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cusparse-cu12 [amd64] | 12.5.8.93 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-cusparselt-cu12 [amd64] | 0.7.1 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-nvjitlink-cu12 [amd64] | 12.8.93 | NVIDIA Proprietary Software | Dynamic linking (loaded at run time by its host program) | — |
| nvidia-nvshmem-cu12 [amd64] | 3.4.5 | LicenseRef-NVIDIA-Proprietary | Dynamic linking (loaded at run time by its host program) | — |
| alsa-lib ← sherpa_onnx | so.2.0.0 | LGPL-2.1-or-later | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package sherpa_onnx (libasound-fb5348bf.so.2.0.0) |
| GCC OpenMP runtime (libgomp) ← torch | so.1 | GPL-3.0-or-later WITH GCC-exception-3.1 | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package torch (libgomp.so.1) |

Operating-system packages (98, all unmodified distribution packages):

| Package | Version | Licence |
|---|---|---|
| at-spi2-common | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more |
| coinor-libcbc3.1 | 2.10.12+ds-1 | EPL-2.0 AND LUCENT |
| coinor-libcgl1 | 0.60.9+ds-1 | EPL-2.0 |
| coinor-libclp1 | 1.17.10+ds-1 | EPL-2.0 AND Expat-CMU~warranty |
| coinor-libcoinmp0 | 1.8.4+dfsg-2 | CPL-1 AND EPL-1 |
| coinor-libcoinutils3v5 | 2.11.11+ds-5 | EPL-1 |
| coinor-libosi1v5 | 0.108.10+ds-2 | EPL-2.0 |
| dirmngr | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more |
| gnupg | 2.4.7-21+deb13u1 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more |
| gnupg-l10n | 2.4.7-21+deb13u1 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more |
| gpg | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more |
| gpg-agent | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more |
| gpgconf | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more |
| gpgsm | 2.4.7-21+deb13u1+b5 | GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more |
| libabw-0.1-1 | 0.1.3-1+b2 | MPL-2.0 AND MPL-1.1 \| GPL-3 \| LGPL-3 |
| libasound2-data | 1.2.14-1+deb13u1 | LGPL-2.1+ |
| libasound2t64 | 1.2.14-1+deb13u1 | LGPL-2.1+ |
| libassuan9 | 3.0.2-2 | LGPL-2.1+ AND LGPL-2.1 AND FSFULLR and 1 more |
| libatk-bridge2.0-0t64 | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more |
| libatk1.0-0t64 | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more |
| libatspi2.0-0t64 | 2.56.2-1+deb13u2 | LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more |
| libavahi-client3 | 0.8-16 | LGPL? AND GPL? AND BSD? |
| libavahi-common-data | 0.8-16 | LGPL? AND GPL? AND BSD? |
| libavahi-common3 | 0.8-16 | LGPL? AND GPL? AND BSD? |
| libcdr-0.1-1 | 0.1.7-1+b3 | MPL-2.0 |
| libclucene-contribs1t64 | 2.3.3.4+dfsg-1.2+b1 | LGPL? AND Apache-2.0? |
| libclucene-core1t64 | 2.3.3.4+dfsg-1.2+b1 | LGPL? AND Apache-2.0? |
| libcmis-0.6-6t64 [amd64] | 0.6.2-2.1+b1 | MPL \| GPL2+ \| LGPL2+ |
| libcmis-0.6-6t64 [arm64] | 0.6.2-2.1+b2 | MPL \| GPL2+ \| LGPL2+ |
| libcolamd3 | 1:7.10.1+dfsg-1 | GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 and 8 more |
| libcups2t64 | 2.4.10-3+deb13u2 | Apache-2.0-with-GPL2-LGPL2-Exception AND Zlib AND Apache-2.0-with-GPL2-LGPL2-Exception or BSD-2-clause |
| libdbus-1-3 | 1.16.2-2 | GPL-2+ AND LGPL-2.1+ AND GPL-2+ or AFL-2.1, and Expat and Tcl-BSDish and 3 more |
| libdconf1 | 0.40.0-5 | LGPL-2+ |
| libe-book-0.1-1 | 0.1.3-2+b4 | MPL-2.0 |
| libelf1t64 | 0.192-4 | GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ and 2 more |
| libeot0 | 0.01-5+b2 | MPL-2.0 AND other |
| libepubgen-0.1-1 | 0.1.1-1+b2 | MPL-2.0 |
| libetonyek-0.1-1 | 0.1.12-1 | MPL 2.0 |
| libfreehand-0.1-1 [amd64] | 0.1.2-3 | MPL-2.0 AND MPL-1.1 \| GPL-3+ \| LGPL-3+ |
| libfreehand-0.1-1 [arm64] | 0.1.2-3+b1 | MPL-2.0 AND MPL-1.1 \| GPL-3+ \| LGPL-3+ |
| libgbm1 | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT and 8 more |
| libgcrypt20 | 1.11.0-7+deb13u1 | GPL? AND LGPL? AND MIT? and 2 more |
| libgfortran5 | 14.2.0-19 | LGPL? AND GPL with runtime exception? AND Artistic? and 4 more |
| libgl1-mesa-dri | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT and 8 more |
| libglx-mesa0 | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT and 8 more |
| libgpg-error0 | 1.51-4 | LGPL-2.1+ AND LGPL-2.1+ or BSD-3-clause AND g10-permissive |
| libgpgme11t64 | 1.24.2-3+deb13u1 | GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 2 more |
| libgpgmepp6t64 | 1.24.2-3+deb13u1 | GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 2 more |
| libharfbuzz-icu0 | 10.2.0-1+deb13u1 | OFL-1.1 AND MIT AND Unicode and 2 more |
| libhunspell-1.7-0 | 1.7.2+really1.7.2-10+b4 | MPL? |
| libhyphen0 | 2.8.8-7+b2 | GPL-2+ or LGPL-2.1+ or MPL-1.1+ |
| libksba8 | 1.6.7-2+b1 | LGPL? AND GPL? |
| liblangtag-common | 0.6.7-1 | LGPL \| MPL |
| liblangtag1 | 0.6.7-1+b2 | LGPL \| MPL |
| libltdl7 | 2.5.4-4 | GPL-2+ |
| libmhash2 | 0.9.9.9-10 | LGPL? |
| libmspub-0.1-1 | 0.1.4-3+b5 | MPL-2.0 |
| libmwaw-0.3-3 | 0.3.22-1+b2 | MPL2.0 \| LGPL-2+ AND BSD |
| libnpth0t64 | 1.8-3 | LGPL-2.1+ |
| libnspr4 | 2:4.36-1 | MPL-2.0 |
| libnss3 | 2:3.110-1+deb13u5 | MPL-2.0 AND Zlib AND BSD-3 and 1 more |
| libodfgen-0.1-1 | 0.1.8-2+b2 | MPL-2.0 \| LGPL-2+ |
| liborcus-0.18-0 | 0.19.2-6+b1 | GPL-2 or GPL-3 AND MPL-2.0 AND MIT and 1 more |
| liborcus-parser-0.18-0 | 0.19.2-6+b1 | GPL-2 or GPL-3 AND MPL-2.0 AND MIT and 1 more |
| libpagemaker-0.0-0 | 0.0.4-1+b2 | MPL-2.0 |
| libpoppler147 | 25.03.0-5+deb13u4 | GPL-2 or GPL-3 |
| libproc2-0 | 2:4.0.4-9 | LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+ |
| libqxp-0.0-0 [amd64] | 0.0.2-1+b4 | MPL-2.0 |
| libqxp-0.0-0 [arm64] | 0.0.2-1+b5 | MPL-2.0 |
| libraptor2-0 | 2.0.16-6 | GPL-3+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or Apache-2.0 and 1 more |
| librdf0t64 | 1.0.17-4+b1 | LGPL? AND Apache-2.0? |
| librevenge-0.0-0 | 0.0.5-3+b2 | MPL-2.0 AND MPL-1.1 \| GPL-3+ \| LGPL-3+ |
| libsensors-config | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more |
| libsensors5 | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more |
| libstaroffice-0.0-0 | 0.0.7-1+b2 | MPL2.0 \| LGPL-2+ AND BSD |
| libsuitesparseconfig7 | 1:7.10.1+dfsg-1 | GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 and 8 more |
| libtext-charwidth-perl | 0.04-11+b4 | Artistic or GPL-1+ |
| libtext-wrapi18n-perl | 0.06-10 | Artistic or GPL-1+ |
| libuno-cppu3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more |
| libuno-cppuhelpergcc3-3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more |
| libuno-purpenvhelpergcc3-3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more |
| libuno-sal3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more |
| libuno-salhelpergcc3-3t64 | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more |
| libvisio-0.1-1 | 0.1.7-1+deb13u1 | MPL-2.0 |
| libwpd-0.10-10 | 0.10.3-2+b2 | GPL? AND LGPL? AND MPL? and 1 more |
| libwpg-0.3-3 | 0.3.4-3+b2 | GPL? AND MPL? AND BSD? |
| libwps-0.4-4 | 0.4.14-2+b2 | MPL-2.0 or LGPL-2.1+ |
| libzmf-0.0-0 | 0.0.2-1+b9 | MPL-2.0 |
| libzxcvbn0 | 2.5+dfsg-2+b2 | CC-BY-SA-3.0 AND Expat AND BSD-3-clause or Expat and 1 more |
| mesa-libgallium | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT and 8 more |
| pinentry-curses | -2 | GPL-2+ AND GPL-2 AND LGPL-3+ or GPL-2+ |
| procps | 2:4.0.4-9 | LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+ |
| sensible-utils | 0.0.25 | GPL-2+ AND All-permissive |
| ucf | 3.0052 | GPL-2 |
| uno-libs-private | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more |
| ure | 4:25.2.3-2+deb13u12 | GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more |
| x11-common | 1:7.7+24+deb13u1 | GPL? AND MIT? |
| xfonts-scalable | 1:1.0.3-1.3 | Bitstream-font? |

137 further components with obligations are identical (name and version) to those in the main image; see the main image section above.

### Render container (lucia-render, optional)

Operating-system packages (6, all unmodified distribution packages):

| Package | Version | Licence |
|---|---|---|
| base-files | 13.8+deb13u7 | GPL-2+ AND verbatim |
| libc-bin | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libc6 | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libssl3t64 | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |

76 further components with obligations are identical (name and version) to those in the main image; see the main image section above.

### Render container, AMD graphics edition (lucia-render, optional)

| Name | Version | Licence | How we use it | Notes |
|---|---|---|---|---|
| mesa-va-drivers | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT and 8 more | Dynamic linking (loaded at run time by its host program) | VA-API hardware codec driver, loaded by FFmpeg |

Operating-system packages (10, all unmodified distribution packages):

| Package | Version | Licence |
|---|---|---|
| base-files | 13.8+deb13u7 | GPL-2+ AND verbatim |
| libc-bin | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libc6 | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libelf1t64 | 0.192-4 | GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ and 2 more |
| libsensors-config | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more |
| libsensors5 | 1:3.6.2-2 | GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more |
| libssl3t64 | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| mesa-libgallium | 25.0.7-2+deb13u1 | GPL-2 AND GPL-1+ AND MIT and 8 more |
| openssl | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |

75 further components with obligations are identical (name and version) to those in the main image; see the main image section above.

### Compute environment (lucia-compute)

| Name | Version | Licence | How we use it | Notes |
|---|---|---|---|---|
| GNU LibreDWG（dwg2dxf·自编） | 0.14 | GPL-3.0-or-later | Separate process (invoked as a command-line subprocess; not linked with our code) | DWG-to-DXF conversion: dwg2dxf is run as a one-off subprocess inside the isolated compute container (time and memory limited; upstream source unmodified); source shipped in the image under /opt/libredwg/share/source/ |
| GCC Fortran runtime (libgfortran) ← scipy [amd64/amd64/arm64/arm64] | so.5.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package scipy (libgfortran-040039e1-0352e75f.so.5.0.0) |
| GCC libquadmath ← scipy | so.0.0.0 | LGPL-2.1-or-later | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package scipy (libquadmath-2284e583.so.0.0.0) |
| GCC OpenMP runtime (libgomp) ← scikit_learn | so.1.0.0 | GPL-3.0-or-later WITH GCC-exception-3.1 | Dynamically linked into our service process (loaded with a Python package) | shipped inside the binary wheel of the Python package scikit_learn (libgomp-e985bcbb.so.1.0.0) |
| DejaVu Sans | — | Bitstream-Vera AND public-domain | Data, font or image files | Latin font (subtitles); licence at /usr/share/doc/fonts-dejavu-core/copyright |

Operating-system packages (6, all unmodified distribution packages):

| Package | Version | Licence |
|---|---|---|
| base-files | 13.8+deb13u7 | GPL-2+ AND verbatim |
| libc-bin | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libc6 | 2.41-12+deb13u4 | GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more |
| libssl3t64 | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |
| openssl-provider-legacy | 3.5.7-1~deb13u3 | Apache-2.0 AND Artistic or GPL-1+ |

69 further components with obligations are identical (name and version) to those in the main image; see the main image section above.

### Third-party programs shipped in the installation kit

Operating-system packages (21, all unmodified distribution packages):

| Package | Version | Licence |
|---|---|---|
| alpine-baselayout | 3.7.2-r1 | GPL-2.0-only |
| alpine-baselayout-data | 3.7.2-r1 | GPL-2.0-only |
| apk-tools | 3.0.9-r0 | GPL-2.0-only |
| bash | 5.3.9-r1 | GPL-3.0-or-later |
| busybox | 1.37.0-r31 | GPL-2.0-only |
| busybox-binsh | 1.37.0-r31 | GPL-2.0-only |
| ca-certificates-bundle | 20261020-r0 | MPL-2.0 AND MIT |
| gdbm | 1.26-r0 | GPL-3.0-or-later |
| keyutils-libs | 1.6.3-r4 | GPL-2.0-or-later AND LGPL-2.0-or-later |
| libapk | 3.0.9-r0 | GPL-2.0-only |
| libcap-ng | 0.8.5-r2 | GPL-2.0-or-later AND LGPL-2.1-or-later |
| libcom_err | 1.47.4-r0 | GPL-2.0-or-later AND LGPL-2.0-or-later AND BSD-3-Clause and 1 more |
| libgcc | 15.2.0-r5 | GPL-2.0-or-later AND LGPL-2.1-or-later |
| libstdc++ | 15.2.0-r5 | GPL-2.0-or-later AND LGPL-2.1-or-later |
| lz4-libs | 1.10.0-r1 | BSD-2-Clause AND GPL-2.0-or-later |
| musl-utils | 1.2.6-r3 | MIT AND BSD-2-Clause AND GPL-2.0-or-later |
| readline | 8.3.3-r1 | GPL-3.0-or-later |
| scanelf | -r1 | GPL-2.0-only |
| setpriv | 2.42.3-r1 | GPL-2.0-or-later |
| ssl_client | 1.37.0-r31 | GPL-2.0-only |
| xz-libs | 5.8.4-r0 | GPL-2.0-or-later AND LGPL-2.1-or-later AND 0BSD and 1 more |

### Desktop app and web front end

| Name | Version | Licence | How we use it | Notes |
|---|---|---|---|---|
| Chromium（Electron 内置） | 152.0.7977.169 | BSD-3-Clause AND LGPL-2.1-or-later | Application runtime (our UI runs inside it) | third-party licence texts shipped as LICENSES.chromium.html |
| AXE-CORE Accessibility Audit | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| Braille Translation Library | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| CF | 152.0.7977.169 | APSL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| Checker Qual | 152.0.7977.169 | GPL-2.0 WITH Classpath-exception-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| Darwin | 152.0.7977.169 | APSL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| Darwin configd | 152.0.7977.169 | APSL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| Eigen | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| ffmpeg | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| glibc | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| gtk | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| hunspell | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| ISimpleDOM COM interfaces for accessibility | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| libbrlapi | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| libsecret | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| libusbx | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| Mozilla Personal Security Manager | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| Mozilla Windows Cert code | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| Netscape Portable Runtime (NSPR) | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| plasma-wayland-protocols | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| Speech Dispatcher | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia-bundle-flac | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia-bundle-mp3 | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia-codec-pcm | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia-codec-vorbis | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia-common | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia-core | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| symphonia-metadata | 152.0.7977.169 | MPL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| url_parse | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| v4l-utils | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| WebKit | 152.0.7977.169 | LGPL | Application runtime (our UI runs inside it) | Chromium third-party component |
| xnu | 152.0.7977.169 | APSL-2.0 | Application runtime (our UI runs inside it) | Chromium third-party component |
| @fontsource/fraunces | 5.2.9 | OFL-1.1 | Data, font or image files | — |
| @fontsource/hanken-grotesk | 5.2.8 | OFL-1.1 | Data, font or image files | — |
| @fontsource/ibm-plex-mono | 5.2.7 | OFL-1.1 | Data, font or image files | — |
| @fontsource/inter | 5.3.0 | OFL-1.1 | Data, font or image files | — |
| Noto Animated Emoji | — | CC-BY-4.0 | Data, font or image files | 18 built-in animated avatar emoji, © Google LLC, resized to 160 px and re-encoded as WebP |

## 3. Full component list

All third-party components in each deliverable (including permissively licensed ones). Full licence texts of Debian / Alpine packages are inside the images at `/usr/share/doc/<package>/copyright`; Python packages carry theirs in their `*.dist-info/` directories; front-end dependencies carry theirs in each npm package.

### Main image (lucia-agent)

**Self-built components (4)**

FFmpeg（自编） 9.0.2 (GPL-2.0-or-later); minizip-ng 4.2.2 (Zlib); nv-codec-headers 13.0.19.1 (MIT); OpenColorIO 2.6.0 (BSD-3-Clause)

**Bundled programs (1)**

Node.js（Playwright 驱动） 24.15.0 (MIT)

**Separately licensed files (2)**

ExifTool BZZ.pm（DjVu 解压模块） 13.25+dfsg-1 (GPL-1.0-or-later); ExifTool Geolocation.dat（GeoNames 数据） 13.25+dfsg-1 (CC-BY-4.0)

**Debian packages (194)**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); base-files 13.8+deb13u8 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like and 1 more); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); curl 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause and 1 more); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 5 more); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ and 12 more); fontconfig 2.15.0-2.3 (MIT-like?); fontconfig-config 2.15.0-2.3 (MIT-like?); fonts-dejavu-core 2.37-8 (bitstream-vera); fonts-dejavu-mono 2.37-8 (bitstream-vera); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); libarchive13t64 3.7.4-4+deb13u1 (BSD-2-clause AND Apache-2.0 AND BSD-4-clause-UCB and 7 more); libatomic1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD and 9 more); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libc6 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libcairo2 1.18.4-1+b1 (MPL? AND MIT-like?); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcom-err2 1.47.2-3+b12 (GPL-2 AND LGPL-2 AND Expat and 7 more); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libcurl4t64 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause and 1 more); libdatrie1 0.2.13-3+b1 (LGPL-2.1+); libdav1d7 1.5.1-1 (BSD-2-clause AND public-domain AND ISC and 1 more); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause and 5 more); libdebconfclient0 0.280 (BSD-2-Clause); libdeflate0 1.23-2 (Expat); libdrm-common 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libexpat1 2.9.0-1~deb13u1 (MIT); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ and 2 more); libfontconfig1 2.15.0-2.3 (MIT-like?); libfreetype6 2.13.3+dfsg-1+deb13u2 (GPL-3+ AND GPL-2+ AND FTL and 10 more); libfribidi0 1.0.16-1 (LGPL-2.1+); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgdbm-compat4t64 1.24-2 (GPL-3+); libgdbm6t64 1.24-2 (GPL-3+); libgif7 5.2.2-1+deb13u1 (MIT AND ISC); libglib2.0-0t64 2.84.4-3~deb13u5 (GPL-2+ AND LGPL-2.1+ AND LGPL-2+ and 11 more); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgnutls30t64 3.8.9-3+deb13u4 (GPL? AND LGPL? AND Apache-2.0? and 4 more); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgraphite2-3 -2+deb13u1 (LGPL-2.1+ or MPL-1.1 or GPL-2+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or MPL-1.1 and 1 more); libgssapi-krb5-2 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); libharfbuzz0b 10.2.0-1+deb13u1 (OFL-1.1 AND MIT AND Unicode and 2 more); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libhwy1t64 1.2.0-2+b2 (Apache-2.0); libicu76 76.1-4 (MIT); libidn2-0 2.3.8-2 (GPL-3+ AND LGPL-3+ or GPL-2+ AND Unicode); libimage-exiftool-perl 13.25+dfsg-1 (Artistic or GPL-1+ AND GPL-1+ AND CC-BY-4.0); libimath-3-1-29t64 3.1.12-1+b3 (imath); libjbig0 2.1-6.1+b2 (GPL-2+); libjpeg62-turbo 1:2.1.5-4 (BSD-BY-LC-NE AND Zlib AND BSD-3-clause and 3 more); libjxl0.11 0.11.2-0.1~deb13u3 (BSD-3-clause-Google AND ISC-License); libk5crypto3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); libkeyutils1 1.6.3-6 (GPL-2+ AND LGPL-2+); libkrb5-3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); libkrb5support0 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); libldap2 2.6.10+dfsg-1 (GPL-2+ AND OpenLDAP-2.8 AND OpenLDAP-2.8 and UMich and F5 and 13 more); libleptonica6 1.84.1-4 (BSD?); liblerc4 4.0.0+ds-5 (Apache-2.0); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD and 5 more); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause and 5 more); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libmp3lame0 3.100-6+b3 (GPL-1+ AND LGPL-2+ AND LGPL-2.1+ and 2 more); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libnghttp2-14 1.64.0-1.1+deb13u2 (Expat); libnghttp3-9 1.8.0-1 (MIT); libnuma1 2.0.19-1 (LGPL? AND GPL?); libopenjp2-7 2.5.3-2.1~deb13u2 (BSD-2 AND MIT AND BSD-3 and 5 more); libopus0 1.5.2-2 (BSD-3-clause AND BSD-2-clause); libp11-kit0 0.25.5-3 (GPL-2+ with Autoconf-data exception AND BSD-3-clause AND FSFULLR and 4 more); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpango-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more); libpangocairo-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more); libpangoft2-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause and 1 more); libperl5.40 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); libpixman-1-0 0.44.0-3 (MIT?); libpng16-16t64 1.6.48-1+deb13u6 (libpng AND expat AND GPL-2+ or BSD-like-with-advertising-clause and 2 more); libpsl5t64 0.21.2-1.1+b1 (MIT AND Chromium); libpystring0 1.1.4-2 (BSD-Modified); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); librtmp1 2.4+20151223.gitfa8646d.1-2+b5 (LGPL? AND GPL?); libsasl2-2 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC and 9 more); libsasl2-modules-db 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC and 9 more); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsepol2 3.8.1-1 (LGPL-2.1+); libsharpyuv0 1.5.0-0.1 (BSD-3-Clause); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libsoxr0 0.1.3-4+b2 (LGPL-2.1+ AND permissive1 AND permissive2 and 1 more); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssh2-1t64 1.11.1-1+deb13u2 (BSD3 AND ISC); libssl3t64 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libsvtav1enc2 2.3.0+dfsg-1 (LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause and 3 more); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libtasn1-6 4.20.0-2+deb13u1 (LGPL? AND GPL?); libtesseract5 5.5.0-1+b1 (Apache-2.0 AND MIT); libthai-data 0.1.29-2 (LGPL-2.1+); libthai0 0.1.29-2+b1 (LGPL-2.1+); libtiff6 4.7.0-3+deb13u3 (Hylafax); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libunistring5 1.3-2 (GPL-3+ AND LGPL-3+ AND LGPL-2+ and 4 more); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libva-drm2 2.22.0-3 (Expat AND Expat-advertising AND other); libva2 2.22.0-3 (Expat AND Expat-advertising AND other); libvpl2 1:2.14.0-1+b1 (MIT); libvpx9 1.15.0-2.1+deb13u1 (BSD-3-Clause AND public-domain AND ISC); libwebp7 1.5.0-0.1 (BSD-3-Clause); libwebpmux3 1.5.0-0.1 (BSD-3-Clause); libx11-6 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-data 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx264-164 2:0.164.3108+git31e19f9-2+b1 (GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ and 4 more); libx265-215 4.1-2 (GPL-2+ AND LGPL-2.1+ AND Expat and 1 more); libxau6 1:1.0.11-1 (MIT-like?); libxcb-render0 1.17.0-2+b1 (MIT?); libxcb-shm0 1.17.0-2+b1 (MIT?); libxcb1 1.17.0-2+b1 (MIT?); libxdmcp6 1:1.1.5-1 (MIT-like?); libxext6 2:1.3.4-1+b3 (MIT? AND MIT-like?); libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 (MIT-1 AND ISC); libxrender1 1:0.9.12-1 (MIT-like?); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyaml-cpp0.8 0.8.0+dfsg-7 (X11); libzimg2 3.0.5+ds1-1+b2 (WTFPL-2); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); perl-modules-5.40 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tesseract-ocr 5.5.0-1+b1 (Apache-2.0 AND MIT); tesseract-ocr-chi-sim 1:4.1.0-2 (Apache-2.0); tesseract-ocr-chi-tra 1:4.1.0-2 (Apache-2.0); tesseract-ocr-deu 1:4.1.0-2 (Apache-2.0); tesseract-ocr-eng 1:4.1.0-2 (Apache-2.0); tesseract-ocr-jpn 1:4.1.0-2 (Apache-2.0); tesseract-ocr-kor 1:4.1.0-2 (Apache-2.0); tesseract-ocr-msa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-osd 1:4.1.0-2 (Apache-2.0); tesseract-ocr-spa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-tha 1:4.1.0-2 (Apache-2.0); tesseract-ocr-vie 1:4.1.0-2 (Apache-2.0); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python packages (108)**

annotated-doc 0.0.4 (MIT); annotated-types 0.7.0 (MIT License); anyio 4.14.2 (MIT); APScheduler 3.11.2 (MIT); asyncpg 0.31.0 (Apache-2.0); av 18.1.0 (BSD-3-Clause); brotli 1.2.1 (MIT); certifi 2026.10.23 (MPL-2.0); cffi 2.0.0 (MIT); charset-normalizer 3.4.7 (MIT); click 8.4.1 (BSD-3-Clause); compact-json 1.8.2 (MIT); cramjam 2.14.0 (MIT); cryptography 50.0.0 (Apache-2.0 OR BSD-3-Clause); cssselect2 0.9.0 (BSD License); ctranslate2 4.8.3 (MIT); distro 1.9.0 (Apache License, Version 2.0); docstring_parser 0.18.0 (MIT); enum-tools 0.13.0 (LGPL-3.0-or-later); et_xmlfile 2.0.0 (MIT); fastapi 0.137.1 (MIT); fastembed 0.9.1 (Apache-2.0); faster-whisper 1.1.0 (MIT); filelock 4.2.4 (MIT); flatbuffers 25.12.19 (Apache 2.0); fonttools 4.63.0 (MIT); fsspec 2026.9.0 (BSD-3-Clause); greenlet 3.5.6 (MIT AND PSF-2.0); h11 0.16.0 (MIT); hf-xet 1.7.0 (Apache-2.0); httpcore 1.0.9 (BSD-3-Clause); httptools 0.7.1 (MIT); httpx 0.28.1 (BSD-3-Clause); huggingface_hub 1.21.0 (Apache-2.0); idna 3.16 (BSD-3-Clause); importlib_resources 7.1.0 (Apache-2.0); jiter 0.15.0 (MIT); lark-oapi 1.6.5 (MIT); loguru 0.7.3 (MIT License); lxml 6.1.1 (BSD-3-Clause); markdown-it-py 4.2.0 (MIT License); mdurl 0.1.2 (MIT License); mmh3 5.3.1 (MIT License); numbers-parser 4.19.0 (MIT); numpy 2.5.4 (BSD-3-Clause AND 0BSD AND MIT and 2 more); onnxruntime 1.31.0 (MIT License); openpyxl 3.1.5 (MIT); packaging 26.2 (Apache-2.0 OR BSD-2-Clause); pillow 13.0.0 (MIT-CMU); pillow_heif 1.8.1 (BSD-3-Clause); playwright 1.60.0 (Apache-2.0); prometheus_client 0.26.0 (Apache-2.0 AND BSD-2-Clause); protobuf 7.36.2 (3-Clause BSD License); psycopg 3.3.4 (LGPL-3.0-only); psycopg-binary 3.3.4 (LGPL-3.0-only); py_rust_stemmers 0.1.8 (MIT); pycparser 3.0 (BSD-3-Clause); pycryptodome 3.23.0 (BSD, Public Domain); pydantic 2.13.4 (MIT); pydantic-settings 2.16.1 (MIT); pydantic_core 2.46.4 (MIT); pydyf 0.12.1 (BSD License); pyee 13.0.1 (MIT); Pygments 2.20.0 (BSD-2-Clause); pypdf 6.21.4 (BSD-3-Clause); pypdfium2 5.14.0 (BSD-3-Clause, Apache-2.0, dependency licenses); pyphen 0.17.2 (GNU General Public License v2 or later (GPLv2+) OR GNU Lesser General Public License v2 or later (LGPLv2+) OR Mozilla Public License 1.1 (MPL 1.1)); pytesseract 0.3.13 (Apache License 2.0); python-dateutil 2.9.0.post0 (Apache-2.0 OR BSD-3-Clause); python-docx 1.2.0 (MIT); python-dotenv 1.2.2 (BSD-3-Clause); python-multipart 0.0.32 (Apache-2.0); python-pptx 1.0.2 (MIT); python-snappy 0.7.3 (BSD); PyYAML 6.0.3 (MIT); rawpy 0.27.1 (MIT); redis 7.4.0 (MIT); reportlab 4.5.1 (BSD License); requests 2.34.2 (Apache-2.0); requests-toolbelt 1.0.0 (Apache 2.0); rich 15.0.0 (MIT); sentry-sdk 2.72.0 (MIT); setuptools 84.2.1 (MIT); shellingham 1.5.4 (ISC License); sigfig 1.4.0 (MIT); silk-python 0.2.8 (BSD); six 1.17.0 (MIT); sniffio (MIT OR Apache-2.0); starlette (BSD-3-Clause); structlog 25.5.0 (MIT OR Apache-2.0); tinycss2 1.5.1 (BSD License); tinyhtml5 2.1.0 (MIT License); tokenizers 0.23.3 (Apache Software License); tqdm 4.67.3 (MPL-2.0 AND MIT); typer 0.25.1 (MIT); typing-inspection 0.4.2 (MIT); typing_extensions 4.15.0 (PSF-2.0); tzlocal 5.3.1 (MIT); urllib3 2.8.0 (MIT); uvicorn 0.47.0 (BSD-3-Clause); uvloop 0.22.1 (MIT License); watchfiles 1.2.0 (MIT); wcwidth 0.9.3 (MIT License); weasyprint 70.0 (BSD License); webencodings 0.5.1 (BSD); websockets 15.0.1 (BSD-3-Clause); xlsxwriter 3.2.9 (BSD-2-Clause); zopfli 0.4.1 (Apache-2.0)

**Libraries bundled in Python wheels (81)**

alsa-lib so.2.0.0 (LGPL-2.1-or-later); Brotli · libbrotlicommon so.1.2.0 (MIT); Brotli · libbrotlidec so.1.2.0 (MIT); CTranslate2 so.4.8.3 (MIT); Cyrus SASL so.3.0.0 (BSD-Attribution-HPND-disclaimer); dav1d so.7.0.0 (BSD-2-Clause); FFmpeg libavcodec so.62.28.102 (LGPL-3.0-or-later); FFmpeg libavdevice so.62.3.102 (LGPL-2.1-or-later); FFmpeg libavfilter so.11.14.102 (LGPL-2.1-or-later); FFmpeg libavformat so.62.12.102 (LGPL-2.1-or-later); FFmpeg libavutil so.60.26.102 (LGPL-3.0-or-later); FFmpeg libswresample so.6.3.102 (LGPL-2.1-or-later); FFmpeg libswscale so.9.5.102 (LGPL-2.1-or-later); FreeType so.6.20.6 (FTL OR GPL-2.0-or-later); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GMP so.10.5.0 (LGPL-3.0-or-later OR GPL-2.0-or-later); GnuTLS so.30.42.0 (LGPL-2.1-or-later); HarfBuzz so.0.61450.0 (MIT); JasPer so.7.0.0 (JasPer-2.0); Kerberos (com_err) so.2.1 (MIT); keyutils so.1.5 (LGPL-2.1-or-later); keyutils so.1.6 (LGPL-2.1-or-later); LAME so.0.0.0 (LGPL-2.0-or-later); libavif so.16.4.2 (BSD-2-Clause); libde265 so.0.2.3 (LGPL-3.0-or-later); libdrm so.2.4.0 (MIT); libheif so.1.23.6 (LGPL-3.0-or-later); libjpeg-turbo so.62.4.0 (IJG AND BSD-3-Clause AND Zlib); libjpeg-turbo so.8.3.2 (IJG AND BSD-3-Clause AND Zlib); libpng · libpng16 so.16.58.0 (Libpng-2.0); libselinux so.1 (public-domain); LibTIFF so.6.3.0 (libtiff); libunistring so.5.2.1 (LGPL-3.0-or-later OR GPL-2.0-or-later); libvpx so.12.0.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp · libwebpdemux so.2.0.17 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libXau so.6.0.0 (MIT); libXau so.6.0.0 (MIT); libxcb so.1.1.0 (MIT); libxcb so.1.1.0 (MIT); libxcb · libxcb-shape so.0.0.0 (MIT); libxcb · libxcb-shm so.0.0.0 (MIT); libxcb · libxcb-xfixes so.0.0.0 (MIT); libxcrypt so.1 (LGPL-2.1-or-later); libxcrypt so.1.1.0 (LGPL-2.1-or-later); Little CMS so.2.0.19 (MIT); Little CMS so.2.0.10 (MIT); MIT Kerberos so.3.3 (MIT); MIT Kerberos (GSSAPI) so.2.2 (MIT); MIT Kerberos (k5crypto) so.3.1 (MIT); MIT Kerberos (support) so.0.1 (MIT); Nettle so.8.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); Nettle (hogweed) so.6.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); oneVPL dispatcher so.2.16 (MIT); OpenBLAS · libscipy_openblas64_  (BSD-3-Clause); opencore-amr · libopencore-amrnb so.0.0.5 (Apache-2.0); opencore-amr · libopencore-amrwb so.0.0.5 (Apache-2.0); OpenJPEG so.2.5.4 (BSD-2-Clause); OpenLDAP (liblber) so.2.0.200 (OLDAP-2.8); OpenLDAP (libldap) so.2.0.200 (OLDAP-2.8); OpenSSL (libcrypto) so.3 (Apache-2.0); OpenSSL (libcrypto)  (Apache-2.0); OpenSSL (libssl) so.3 (Apache-2.0); Opus so.0.11.1 (BSD-3-Clause); PCRE so.1.2.0 (BSD-3-Clause); PCRE · libpcre2-8 so.0.7.1 (BSD-3-Clause); PostgreSQL client (libpq) so.5.18 (PostgreSQL); SVT-AV1 so.4.1.0 (BSD-3-Clause-Clear); x264 so.165 (GPL-2.0-or-later); x265 so.216 (GPL-2.0-or-later); x265 so.217 (GPL-2.0-or-later); XZ Utils (liblzma) so.5.8.4 (0BSD); Zstandard so.1.5.7 (BSD-3-Clause OR GPL-2.0-only)

**Fonts (1)**

Droid Sans Fallback  (Apache-2.0)

**Model weights (2)**

bge-small-zh BAAI/bge-small-zh-v1.5 (MIT); multilingual-e5-large intfloat/multilingual-e5-large (MIT)

2 further permissively licensed (MIT / Apache-2.0) Python client libraries are not listed by name here; their full licence texts are inside the image in their `*.dist-info/` directories.

### Recognition image (lucia-kbvision)

**Self-built components (1)**

GNU LibreDWG（dwg2dxf·自编） 0.14 (GPL-3.0-or-later)

**Bundled programs (6)**

Chromium headless shell（Playwright） 148.0.7778.96 (BSD-3-Clause AND LGPL-2.1-or-later); FireRedASR2S（源码） 0.0.1 (Apache-2.0); llama.cpp（CPU 版） ggml 0.26.0 (MIT); llama.cpp（NVIDIA 显卡版） ggml 0.26.0 (MIT); Node.js（Playwright 驱动） 24.15.0 (MIT); Playwright FFmpeg 构建 r1011 (LGPL-2.1-or-later)

**Debian packages (352)**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); at-spi2-common 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more); base-files 13.8+deb13u8 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like and 1 more); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coinor-libcbc3.1 2.10.12+ds-1 (EPL-2.0 AND LUCENT); coinor-libcgl1 0.60.9+ds-1 (EPL-2.0); coinor-libclp1 1.17.10+ds-1 (EPL-2.0 AND Expat-CMU~warranty); coinor-libcoinmp0 1.8.4+dfsg-2 (CPL-1 AND EPL-1); coinor-libcoinutils3v5 2.11.11+ds-5 (EPL-1); coinor-libosi1v5 0.108.10+ds-2 (EPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); curl 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause and 1 more); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 5 more); dirmngr 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ and 12 more); fontconfig 2.15.0-2.3 (MIT-like?); fontconfig-config 2.15.0-2.3 (MIT-like?); fonts-dejavu-core 2.37-8 (bitstream-vera); fonts-dejavu-mono 2.37-8 (bitstream-vera); fonts-freefont-ttf 20211204+svn4273-2 (GPL-3+ AND GPL-3+ with Special Font Exception); fonts-ipafont-gothic 00303-23 (IPA-1); fonts-liberation 1:2.1.5-3 (SIL-OFL-1.1); fonts-noto-color-emoji 2.051-0+deb13u1 (Apache-2.0 AND SIL-1.1); fonts-opensymbol 4:102.12+LibO25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); fonts-tlwg-loma-otf 1:0.7.3-1 (GPL-2+ AND GPL-2+ with Font exception AND LPPL and 1 more); fonts-unifont 1:15.1.01-1 (GPL-2+); fonts-wqy-zenhei 0.9.45-8 (GPL?); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); gnupg 2.4.7-21+deb13u1 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more); gnupg-l10n 2.4.7-21+deb13u1 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more); gpg 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more); gpg-agent 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more); gpgconf 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more); gpgsm 2.4.7-21+deb13u1+b5 (GPL-3+ AND LGPL-2.1+ AND LGPL-3+ or GPL-2+ and 4 more); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); libabsl20240722 20240722.0-4 (Apache-2.0); libabw-0.1-1 0.1.3-1+b2 (MPL-2.0 AND MPL-1.1 | GPL-3 | LGPL-3); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); libarchive13t64 3.7.4-4+deb13u1 (BSD-2-clause AND Apache-2.0 AND BSD-4-clause-UCB and 7 more); libargon2-1 0~20190702+dfsg-4+b2 (CC0 or Apache-2.0); libasound2-data 1.2.14-1+deb13u1 (LGPL-2.1+); libasound2t64 1.2.14-1+deb13u1 (LGPL-2.1+); libassuan9 3.0.2-2 (LGPL-2.1+ AND LGPL-2.1 AND FSFULLR and 1 more); libatk-bridge2.0-0t64 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more); libatk1.0-0t64 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more); libatomic1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libatspi2.0-0t64 2.56.2-1+deb13u2 (LGPL-2+ AND LGPL-2.1+ AND AFL-2.1 or GPL-2+ and 1 more); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libavahi-client3 0.8-16 (LGPL? AND GPL? AND BSD?); libavahi-common-data 0.8-16 (LGPL? AND GPL? AND BSD?); libavahi-common3 0.8-16 (LGPL? AND GPL? AND BSD?); libblas3 3.12.1-6 (BSD-3-clause AND BSD-3-clause-intel); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libboost-iostreams1.83.0 1.83.0-4.2 (BSL-1.0 AND Apache-2.0 AND Zlib and 16 more); libboost-locale1.83.0 1.83.0-4.2 (BSL-1.0 AND Apache-2.0 AND Zlib and 16 more); libboost-thread1.83.0 1.83.0-4.2 (BSL-1.0 AND Apache-2.0 AND Zlib and 16 more); libbox2d2 2.4.1-3+b3 (Expat AND Apache-2.0 AND Zlib); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD and 9 more); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libc6 2.41-12+deb13u5 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libcairo2 1.18.4-1+b1 (MPL? AND MIT-like?); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcdr-0.1-1 0.1.7-1+b3 (MPL-2.0); libclucene-contribs1t64 2.3.3.4+dfsg-1.2+b1 (LGPL? AND Apache-2.0?); libclucene-core1t64 2.3.3.4+dfsg-1.2+b1 (LGPL? AND Apache-2.0?); libcmis-0.6-6t64 0.6.2-2.1+b1 (MPL | GPL2+ | LGPL2+); libcmis-0.6-6t64 0.6.2-2.1+b2 (MPL | GPL2+ | LGPL2+); libcolamd3 1:7.10.1+dfsg-1 (GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 and 8 more); libcom-err2 1.47.2-3+b12 (GPL-2 AND LGPL-2 AND Expat and 7 more); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libcups2t64 2.4.10-3+deb13u2 (Apache-2.0-with-GPL2-LGPL2-Exception AND Zlib AND Apache-2.0-with-GPL2-LGPL2-Exception or BSD-2-clause); libcurl3t64-gnutls 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause and 1 more); libcurl4t64 8.14.1-2+deb13u7 (curl AND ISC AND BSD-3-clause and 1 more); libdatrie1 0.2.13-3+b1 (LGPL-2.1+); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause and 5 more); libdbus-1-3 1.16.2-2 (GPL-2+ AND LGPL-2.1+ AND GPL-2+ or AFL-2.1, and Expat and Tcl-BSDish and 3 more); libdconf1 0.40.0-5 (LGPL-2+); libdebconfclient0 0.280 (BSD-2-Clause); libdeflate0 1.23-2 (Expat); libdrm-amdgpu1 2.4.124-2 (MIT?); libdrm-common 2.4.124-2 (MIT?); libdrm-intel1 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libe-book-0.1-1 0.1.3-2+b4 (MPL-2.0); libedit2 3.1-20250104-1 (BSD-3-clause); libelf1t64 0.192-4 (GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ and 2 more); libeot0 0.01-5+b2 (MPL-2.0 AND other); libepubgen-0.1-1 0.1.1-1+b2 (MPL-2.0); libetonyek-0.1-1 0.1.12-1 (MPL 2.0); libexpat1 2.9.0-1~deb13u1 (MIT); libexttextcat-2.0-0 3.4.7-1+b1 (BSD?); libexttextcat-data 3.4.7-1 (BSD?); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ and 2 more); libfontconfig1 2.15.0-2.3 (MIT-like?); libfontenc1 1:1.1.8-1+b2 (MIT?); libfreehand-0.1-1 0.1.2-3 (MPL-2.0 AND MPL-1.1 | GPL-3+ | LGPL-3+); libfreehand-0.1-1 0.1.2-3+b1 (MPL-2.0 AND MPL-1.1 | GPL-3+ | LGPL-3+); libfreetype6 2.13.3+dfsg-1+deb13u2 (GPL-3+ AND GPL-2+ AND FTL and 10 more); libfribidi0 1.0.16-1 (LGPL-2.1+); libgbm1 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT and 8 more); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgcrypt20 1.11.0-7+deb13u1 (GPL? AND LGPL? AND MIT? and 2 more); libgdbm6t64 1.24-2 (GPL-3+); libgfortran5 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgif7 5.2.2-1+deb13u1 (MIT AND ISC); libgl1 1.7.0-1+b2 (MIT AND Apache-2.0 AND BSD-1-clause); libgl1-mesa-dri 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT and 8 more); libglib2.0-0t64 2.84.4-3~deb13u5 (GPL-2+ AND LGPL-2.1+ AND LGPL-2+ and 11 more); libglvnd0 1.7.0-1+b2 (MIT AND Apache-2.0 AND BSD-1-clause); libglx-mesa0 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT and 8 more); libglx0 1.7.0-1+b2 (MIT AND Apache-2.0 AND BSD-1-clause); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgnutls30t64 3.8.9-3+deb13u4 (GPL? AND LGPL? AND Apache-2.0? and 4 more); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgpg-error0 1.51-4 (LGPL-2.1+ AND LGPL-2.1+ or BSD-3-clause AND g10-permissive); libgpgme11t64 1.24.2-3+deb13u1 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 2 more); libgpgmepp6t64 1.24.2-3+deb13u1 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 2 more); libgraphite2-3 -2+deb13u1 (LGPL-2.1+ or MPL-1.1 or GPL-2+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or MPL-1.1 and 1 more); libgssapi-krb5-2 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); libharfbuzz-icu0 10.2.0-1+deb13u1 (OFL-1.1 AND MIT AND Unicode and 2 more); libharfbuzz0b 10.2.0-1+deb13u1 (OFL-1.1 AND MIT AND Unicode and 2 more); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libhunspell-1.7-0 1.7.2+really1.7.2-10+b4 (MPL?); libhyphen0 2.8.8-7+b2 (GPL-2+ or LGPL-2.1+ or MPL-1.1+); libice6 2:1.1.1-1 (MIT-like?); libicu76 76.1-4 (MIT); libidn2-0 2.3.8-2 (GPL-3+ AND LGPL-3+ or GPL-2+ AND Unicode); libjbig0 2.1-6.1+b2 (GPL-2+); libjpeg62-turbo 1:2.1.5-4 (BSD-BY-LC-NE AND Zlib AND BSD-3-clause and 3 more); libk5crypto3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); libkeyutils1 1.6.3-6 (GPL-2+ AND LGPL-2+); libkrb5-3 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); libkrb5support0 1.21.3-5+deb13u1 (GPL? AND MIT? AND MIT-like? and 1 more); libksba8 1.6.7-2+b1 (LGPL? AND GPL?); liblangtag-common 0.6.7-1 (LGPL | MPL); liblangtag1 0.6.7-1+b2 (LGPL | MPL); liblapack3 3.12.1-6 (BSD-3-clause AND BSD-3-clause-intel); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); libldap2 2.6.10+dfsg-1 (GPL-2+ AND OpenLDAP-2.8 AND OpenLDAP-2.8 and UMich and F5 and 13 more); libleptonica6 1.84.1-4 (BSD?); liblerc4 4.0.0+ds-5 (Apache-2.0); libllvm19 1:19.1.7-3+b1 (APACHE-2-LLVM-EXCEPTIONS AND MIT AND BSD-3-clause and 3 more); libltdl7 2.5.4-4 (GPL-2+); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD and 5 more); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause and 5 more); libmhash2 0.9.9.9-10 (LGPL?); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libmspub-0.1-1 0.1.4-3+b5 (MPL-2.0); libmwaw-0.3-3 0.3.22-1+b2 (MPL2.0 | LGPL-2+ AND BSD); libmythes-1.2-0 2:1.2.5-1+b2 (MIT-like? AND BSD?); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libnghttp2-14 1.64.0-1.1+deb13u2 (Expat); libnghttp3-9 1.8.0-1 (MIT); libngtcp2-16 1.11.0-1+deb13u1 (MIT); libngtcp2-crypto-gnutls8 1.11.0-1+deb13u1 (MIT); libnpth0t64 1.8-3 (LGPL-2.1+); libnspr4 2:4.36-1 (MPL-2.0); libnss3 2:3.110-1+deb13u5 (MPL-2.0 AND Zlib AND BSD-3 and 1 more); libnumbertext-1.0-0 1.0.11-4+b2 (LGPL-3+ or BSD-3-clause AND CC-BY-SA-3.0 or LGPL-3+ or BSD-3-clause); libnumbertext-data 1.0.11-4 (LGPL-3+ or BSD-3-clause AND CC-BY-SA-3.0 or LGPL-3+ or BSD-3-clause); libodfgen-0.1-1 0.1.8-2+b2 (MPL-2.0 | LGPL-2+); libopenjp2-7 2.5.3-2.1~deb13u2 (BSD-2 AND MIT AND BSD-3 and 5 more); liborcus-0.18-0 0.19.2-6+b1 (GPL-2 or GPL-3 AND MPL-2.0 AND MIT and 1 more); liborcus-parser-0.18-0 0.19.2-6+b1 (GPL-2 or GPL-3 AND MPL-2.0 AND MIT and 1 more); libp11-kit0 0.25.5-3 (GPL-2+ with Autoconf-data exception AND BSD-3-clause AND FSFULLR and 4 more); libpagemaker-0.0-0 0.0.4-1+b2 (MPL-2.0); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpango-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more); libpangocairo-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more); libpangoft2-1.0-0 1.56.3-1 (LGPL-2+ and LGPL-2.1+ AND LGPL-2+ AND LGPL-2+ and TCL and 3 more); libpciaccess0 0.17-3+b3 (MIT? AND MIT-like?); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause and 1 more); libpixman-1-0 0.44.0-3 (MIT?); libpng16-16t64 1.6.48-1+deb13u6 (libpng AND expat AND GPL-2+ or BSD-like-with-advertising-clause and 2 more); libpoppler147 25.03.0-5+deb13u4 (GPL-2 or GPL-3); libproc2-0 2:4.0.4-9 (LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+); libpsl5t64 0.21.2-1.1+b1 (MIT AND Chromium); libqxp-0.0-0 0.0.2-1+b4 (MPL-2.0); libqxp-0.0-0 0.0.2-1+b5 (MPL-2.0); libraptor2-0 2.0.16-6 (GPL-3+ AND LGPL-2.1+ AND LGPL-2.1+ or GPL-2+ or Apache-2.0 and 1 more); librasqal3t64 0.9.33-2.1+b2 (LGPL-2.1+ or GPL-2+ or Apache-2.0+ AND public-domain); librdf0t64 1.0.17-4+b1 (LGPL? AND Apache-2.0?); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libreoffice-base-core 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-calc-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-common 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-core-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-draw-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-impress-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-style-colibre 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-uiconfig-calc 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-uiconfig-common 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-uiconfig-draw 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-uiconfig-impress 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libreoffice-writer-nogui 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); librevenge-0.0-0 0.0.5-3+b2 (MPL-2.0 AND MPL-1.1 | GPL-3+ | LGPL-3+); librtmp1 2.4+20151223.gitfa8646d.1-2+b5 (LGPL? AND GPL?); libsasl2-2 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC and 9 more); libsasl2-modules-db 2.1.28+dfsg1-9 (BSD-3-Clause-Attribution AND BSD-3-clause AND BSD-4-clause-UC and 9 more); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsensors-config 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more); libsensors5 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more); libsepol2 3.8.1-1 (LGPL-2.1+); libsharpyuv0 1.5.0-0.1 (BSD-3-Clause); libsm6 2:1.2.6-1 (MIT-like?); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssh2-1t64 1.11.1-1+deb13u2 (BSD3 AND ISC); libssl3t64 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); libstaroffice-0.0-0 0.0.7-1+b2 (MPL2.0 | LGPL-2+ AND BSD); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libsuitesparseconfig7 1:7.10.1+dfsg-1 (GPL-2+ AND BSD-2-clause and GPL-2 AND GPL-3 and 8 more); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libtasn1-6 4.20.0-2+deb13u1 (LGPL? AND GPL?); libtesseract5 5.5.0-1+b1 (Apache-2.0 AND MIT); libtext-charwidth-perl 0.04-11+b4 (Artistic or GPL-1+); libtext-wrapi18n-perl 0.06-10 (Artistic or GPL-1+); libthai-data 0.1.29-2 (LGPL-2.1+); libthai0 0.1.29-2+b1 (LGPL-2.1+); libtiff6 4.7.0-3+deb13u3 (Hylafax); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libunistring5 1.3-2 (GPL-3+ AND LGPL-3+ AND LGPL-2+ and 4 more); libuno-cppu3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libuno-cppuhelpergcc3-3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libuno-purpenvhelpergcc3-3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libuno-sal3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libuno-salhelpergcc3-3t64 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); libunwind8 1.8.1-0.1 (Expat); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libvisio-0.1-1 0.1.7-1+deb13u1 (MPL-2.0); libvulkan1 1.4.309.0-1 (Apache-2.0 AND MIT); libwayland-server0 1.23.1-3 (X11); libwebp7 1.5.0-0.1 (BSD-3-Clause); libwebpmux3 1.5.0-0.1 (BSD-3-Clause); libwpd-0.10-10 0.10.3-2+b2 (GPL? AND LGPL? AND MPL? and 1 more); libwpg-0.3-3 0.3.4-3+b2 (GPL? AND MPL? AND BSD?); libwps-0.4-4 0.4.14-2+b2 (MPL-2.0 or LGPL-2.1+); libx11-6 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-data 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-xcb1 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libxau6 1:1.0.11-1 (MIT-like?); libxaw7 2:1.0.16-1 (MIT? AND MIT-like?); libxcb-dri3-0 1.17.0-2+b1 (MIT?); libxcb-glx0 1.17.0-2+b1 (MIT?); libxcb-present0 1.17.0-2+b1 (MIT?); libxcb-randr0 1.17.0-2+b1 (MIT?); libxcb-render0 1.17.0-2+b1 (MIT?); libxcb-shm0 1.17.0-2+b1 (MIT?); libxcb-sync1 1.17.0-2+b1 (MIT?); libxcb-xfixes0 1.17.0-2+b1 (MIT?); libxcb1 1.17.0-2+b1 (MIT?); libxcomposite1 1:0.4.6-1 (MIT? AND MIT-like?); libxdamage1 1:1.1.6-1+b2 (MIT-like?); libxdmcp6 1:1.1.5-1 (MIT-like?); libxext6 2:1.3.4-1+b3 (MIT? AND MIT-like?); libxfixes3 1:6.0.0-2+b4 (MIT? AND MIT-like?); libxfont2 1:2.0.6-1+deb13u1 (MIT? AND MIT-like? AND BSD?); libxi6 2:1.8.2-1 (MIT? AND MIT-like?); libxkbcommon0 1.7.0-2 (MIT? AND MIT-like?); libxkbfile1 1:1.1.0-1+b4 (MIT-like?); libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 (MIT-1 AND ISC); libxmlsec1t64 1.2.41-1+b1 (MIT?); libxmlsec1t64-nss 1.2.41-1+b1 (MIT?); libxmu6 2:1.1.3-3+b4 (MIT? AND MIT-like?); libxpm4 1:3.5.17-1+deb13u1 (MIT?); libxrandr2 2:1.5.4-1+b3 (MIT-like?); libxrender1 1:0.9.12-1 (MIT-like?); libxshmfence1 -1 (MIT-like?); libxslt1.1 1.1.35-1.2+deb13u3 (MIT?); libxt6t64 1:1.2.1-1.2+b2 (MIT? AND MIT-like?); libxxf86vm1 1:1.1.4-1+b4 (MIT?); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyajl2 2.1.0-5+b2 (ISC); libz3-4 4.13.3-1 (Expat); libzmf-0.0-0 0.0.2-1+b9 (MPL-2.0); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); libzxcvbn0 2.5+dfsg-2+b2 (CC-BY-SA-3.0 AND Expat AND BSD-3-clause or Expat and 1 more); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mesa-libgallium 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT and 8 more); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.9-1~deb13u1 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); pinentry-curses -2 (GPL-2+ AND GPL-2 AND LGPL-3+ or GPL-2+); procps 2:4.0.4-9 (LGPL-2.1+ AND LGPL-2.0+ AND GPL-2.0+); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sensible-utils 0.0.25 (GPL-2+ AND All-permissive); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tesseract-ocr 5.5.0-1+b1 (Apache-2.0 AND MIT); tesseract-ocr-chi-sim 1:4.1.0-2 (Apache-2.0); tesseract-ocr-chi-tra 1:4.1.0-2 (Apache-2.0); tesseract-ocr-deu 1:4.1.0-2 (Apache-2.0); tesseract-ocr-eng 1:4.1.0-2 (Apache-2.0); tesseract-ocr-jpn 1:4.1.0-2 (Apache-2.0); tesseract-ocr-kor 1:4.1.0-2 (Apache-2.0); tesseract-ocr-msa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-osd 1:4.1.0-2 (Apache-2.0); tesseract-ocr-spa 1:4.1.0-2 (Apache-2.0); tesseract-ocr-tha 1:4.1.0-2 (Apache-2.0); tesseract-ocr-vie 1:4.1.0-2 (Apache-2.0); tzdata 2026f-0+deb13u1 (public-domain); ucf 3.0052 (GPL-2); uno-libs-private 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); ure 4:25.2.3-2+deb13u12 (GPL-2+ AND GPL-3+ AND MPL-2.0 and 9 more); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); x11-common 1:7.7+24+deb13u1 (GPL? AND MIT?); x11-xkb-utils 7.7+9 (MIT? AND MIT-like?); xfonts-encodings 1:1.0.4-2.2 (public-domain?); xfonts-scalable 1:1.0.3-1.3 (Bitstream-font?); xfonts-utils 1:7.7+7 (MIT? AND MIT-like? AND BSD?); xkb-data 2.42-1 (MIT? AND MIT-like?); xserver-common 2:21.1.16-1.3+deb13u4 (MIT? AND MIT-like? AND BSD?); xvfb 2:21.1.16-1.3+deb13u4 (MIT? AND MIT-like? AND BSD?); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python packages (141)**

annotated-doc 0.0.4 (MIT); annotated-types 0.7.0 (MIT License); anyio 4.14.2 (MIT); APScheduler 3.11.2 (MIT); asyncpg 0.31.0 (Apache-2.0); av 18.1.0 (BSD-3-Clause); brotli 1.2.1 (MIT); certifi 2026.10.23 (MPL-2.0); cffi 2.0.0 (MIT); charset-normalizer 3.4.7 (MIT); click 8.4.1 (BSD-3-Clause); compact-json 1.8.2 (MIT); cramjam 2.14.0 (MIT); cryptography 50.0.0 (Apache-2.0 OR BSD-3-Clause); cssselect2 0.9.0 (BSD License); ctranslate2 4.8.3 (MIT); cuda-bindings 12.9.4 (LicenseRef-NVIDIA-SOFTWARE-LICENSE); cuda-pathfinder 1.6.0 (Apache-2.0); distro 1.9.0 (Apache License, Version 2.0); docstring_parser 0.18.0 (MIT); enum-tools 0.13.0 (LGPL-3.0-or-later); et_xmlfile 2.0.0 (MIT); ezdxf 1.4.5 (MIT License); fastapi 0.137.1 (MIT); fastembed 0.9.1 (Apache-2.0); faster-whisper 1.1.0 (MIT); filelock 4.2.4 (MIT); flatbuffers 25.12.19 (Apache 2.0); fonttools 4.63.0 (MIT); fsspec 2026.9.0 (BSD-3-Clause); greenlet 3.5.6 (MIT AND PSF-2.0); h11 0.16.0 (MIT); hf-xet 1.7.0 (Apache-2.0); httpcore 1.0.9 (BSD-3-Clause); httptools 0.7.1 (MIT); httpx 0.28.1 (BSD-3-Clause); huggingface_hub 1.21.0 (Apache-2.0); idna 3.16 (BSD-3-Clause); importlib_resources 7.1.0 (Apache-2.0); Jinja2 3.1.6 (BSD License); jiter 0.15.0 (MIT); kaldi-native-fbank 1.22.3 (Apache-2.0); lark-oapi 1.6.5 (MIT); loguru 0.7.3 (MIT License); lxml 6.1.1 (BSD-3-Clause); markdown-it-py 4.2.0 (MIT License); MarkupSafe 3.0.3 (BSD-3-Clause); mdurl 0.1.2 (MIT License); mmh3 5.3.1 (MIT License); mpmath (BSD); networkx 3.6.1 (BSD-3-Clause); numbers-parser 4.19.0 (MIT); numpy 2.5.4 (BSD-3-Clause AND 0BSD AND MIT and 2 more); nvidia-cublas-cu12 12.8.4.1 (NVIDIA Proprietary Software); nvidia-cuda-cupti-cu12 12.8.90 (NVIDIA Proprietary Software); nvidia-cuda-nvrtc-cu12 12.8.93 (NVIDIA Proprietary Software); nvidia-cuda-runtime-cu12 12.8.90 (NVIDIA Proprietary Software); nvidia-cudnn-cu12 9.10.2.21 (LicenseRef-NVIDIA-Proprietary); nvidia-cufft-cu12 11.3.3.83 (NVIDIA Proprietary Software); nvidia-cufile-cu12 1.13.1.3 (NVIDIA Proprietary Software); nvidia-curand-cu12 10.3.9.90 (NVIDIA Proprietary Software); nvidia-cusolver-cu12 11.7.3.90 (NVIDIA Proprietary Software); nvidia-cusparse-cu12 12.5.8.93 (NVIDIA Proprietary Software); nvidia-cusparselt-cu12 0.7.1 (NVIDIA Proprietary Software); nvidia-nccl-cu12 2.27.5 (BSD-3-Clause); nvidia-nvjitlink-cu12 12.8.93 (NVIDIA Proprietary Software); nvidia-nvshmem-cu12 3.4.5 (LicenseRef-NVIDIA-Proprietary); nvidia-nvtx-cu12 12.8.90 (Apache 2.0); olefile 0.47 (BSD-2-Clause AND HPND); onnxruntime 1.31.0 (MIT License); openpyxl 3.1.5 (MIT); packaging 26.2 (Apache-2.0 OR BSD-2-Clause); pillow 13.0.0 (MIT-CMU); pillow_heif 1.8.1 (BSD-3-Clause); playwright 1.60.0 (Apache-2.0); prometheus_client 0.26.0 (Apache-2.0 AND BSD-2-Clause); protobuf 7.36.2 (3-Clause BSD License); psycopg 3.3.4 (LGPL-3.0-only); psycopg-binary 3.3.4 (LGPL-3.0-only); py_rust_stemmers 0.1.8 (MIT); pycparser 3.0 (BSD-3-Clause); pycryptodome 3.23.0 (BSD, Public Domain); pydantic 2.13.4 (MIT); pydantic-settings 2.16.1 (MIT); pydantic_core 2.46.4 (MIT); pydyf 0.12.1 (BSD License); pyee 13.0.1 (MIT); Pygments 2.20.0 (BSD-2-Clause); pyparsing 3.3.2 (MIT); pypdf 6.21.4 (BSD-3-Clause); pypdfium2 5.14.0 (BSD-3-Clause, Apache-2.0, dependency licenses); pyphen 0.17.2 (GNU General Public License v2 or later (GPLv2+) OR GNU Lesser General Public License v2 or later (LGPLv2+) OR Mozilla Public License 1.1 (MPL 1.1)); pytesseract 0.3.13 (Apache License 2.0); python-dateutil 2.9.0.post0 (Apache-2.0 OR BSD-3-Clause); python-docx 1.2.0 (MIT); python-dotenv 1.2.2 (BSD-3-Clause); python-multipart 0.0.32 (Apache-2.0); python-pptx 1.0.2 (MIT); python-snappy 0.7.3 (BSD); PyYAML 6.0.3 (MIT); rawpy 0.27.1 (MIT); redis 7.4.0 (MIT); reportlab 4.5.1 (BSD License); requests 2.34.2 (Apache-2.0); requests-toolbelt 1.0.0 (Apache 2.0); rich 15.0.0 (MIT); safetensors 0.8.0 (Apache Software License); sentencepiece 0.2.2 (Apache-2.0); sentry-sdk 2.72.0 (MIT); setuptools 84.2.1 (MIT); shellingham 1.5.4 (ISC License); sherpa-onnx-core 2.0.1 (Apache-2.0); sherpa_onnx 2.0.1 (Apache licensed, as found in the LICENSE file); sigfig 1.4.0 (MIT); silk-python 0.2.8 (BSD); six 1.17.0 (MIT); sniffio (MIT OR Apache-2.0); starlette (BSD-3-Clause); structlog 25.5.0 (MIT OR Apache-2.0); sympy 1.14.0 (BSD); tinycss2 1.5.1 (BSD License); tinyhtml5 2.1.0 (MIT License); tokenizers 0.23.3 (Apache Software License); torch 2.10.0+cu128 (BSD-3-Clause); torch 2.10.0+cpu (BSD-3-Clause); tqdm 4.67.3 (MPL-2.0 AND MIT); triton 3.6.0 (MIT License); typer 0.25.1 (MIT); typing-inspection 0.4.2 (MIT); typing_extensions 4.15.0 (PSF-2.0); tzlocal 5.3.1 (MIT); urllib3 2.8.0 (MIT); uvicorn 0.47.0 (BSD-3-Clause); uvloop 0.22.1 (MIT License); watchfiles 1.2.0 (MIT); wcwidth 0.9.3 (MIT License); weasyprint 70.0 (BSD License); webencodings 0.5.1 (BSD); websockets 15.0.1 (BSD-3-Clause); xlsxwriter 3.2.9 (BSD-2-Clause); zopfli 0.4.1 (Apache-2.0)

**Libraries bundled in Python wheels (83)**

alsa-lib so.2.0.0 (LGPL-2.1-or-later); alsa-lib so.2.0.0 (LGPL-2.1-or-later); Brotli · libbrotlicommon so.1.2.0 (MIT); Brotli · libbrotlidec so.1.2.0 (MIT); CTranslate2 so.4.8.3 (MIT); Cyrus SASL so.3.0.0 (BSD-Attribution-HPND-disclaimer); dav1d so.7.0.0 (BSD-2-Clause); FFmpeg libavcodec so.62.28.102 (LGPL-3.0-or-later); FFmpeg libavdevice so.62.3.102 (LGPL-2.1-or-later); FFmpeg libavfilter so.11.14.102 (LGPL-2.1-or-later); FFmpeg libavformat so.62.12.102 (LGPL-2.1-or-later); FFmpeg libavutil so.60.26.102 (LGPL-3.0-or-later); FFmpeg libswresample so.6.3.102 (LGPL-2.1-or-later); FFmpeg libswscale so.9.5.102 (LGPL-2.1-or-later); FreeType so.6.20.6 (FTL OR GPL-2.0-or-later); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC OpenMP runtime (libgomp) so.1 (GPL-3.0-or-later WITH GCC-exception-3.1); GMP so.10.5.0 (LGPL-3.0-or-later OR GPL-2.0-or-later); GnuTLS so.30.42.0 (LGPL-2.1-or-later); HarfBuzz so.0.61450.0 (MIT); JasPer so.7.0.0 (JasPer-2.0); Kerberos (com_err) so.2.1 (MIT); keyutils so.1.5 (LGPL-2.1-or-later); keyutils so.1.6 (LGPL-2.1-or-later); LAME so.0.0.0 (LGPL-2.0-or-later); libavif so.16.4.2 (BSD-2-Clause); libde265 so.0.2.3 (LGPL-3.0-or-later); libdrm so.2.4.0 (MIT); libheif so.1.23.6 (LGPL-3.0-or-later); libjpeg-turbo so.62.4.0 (IJG AND BSD-3-Clause AND Zlib); libjpeg-turbo so.8.3.2 (IJG AND BSD-3-Clause AND Zlib); libpng · libpng16 so.16.58.0 (Libpng-2.0); libselinux so.1 (public-domain); LibTIFF so.6.3.0 (libtiff); libunistring so.5.2.1 (LGPL-3.0-or-later OR GPL-2.0-or-later); libvpx so.12.0.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp so.7.2.0 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp · libwebpdemux so.2.0.17 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libXau so.6.0.0 (MIT); libXau so.6.0.0 (MIT); libxcb so.1.1.0 (MIT); libxcb so.1.1.0 (MIT); libxcb · libxcb-shape so.0.0.0 (MIT); libxcb · libxcb-shm so.0.0.0 (MIT); libxcb · libxcb-xfixes so.0.0.0 (MIT); libxcrypt so.1 (LGPL-2.1-or-later); libxcrypt so.1.1.0 (LGPL-2.1-or-later); Little CMS so.2.0.19 (MIT); Little CMS so.2.0.10 (MIT); MIT Kerberos so.3.3 (MIT); MIT Kerberos (GSSAPI) so.2.2 (MIT); MIT Kerberos (k5crypto) so.3.1 (MIT); MIT Kerberos (support) so.0.1 (MIT); Nettle so.8.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); Nettle (hogweed) so.6.11 (LGPL-3.0-or-later OR GPL-2.0-or-later); oneVPL dispatcher so.2.16 (MIT); OpenBLAS · libscipy_openblas64_  (BSD-3-Clause); opencore-amr · libopencore-amrnb so.0.0.5 (Apache-2.0); opencore-amr · libopencore-amrwb so.0.0.5 (Apache-2.0); OpenJPEG so.2.5.4 (BSD-2-Clause); OpenLDAP (liblber) so.2.0.200 (OLDAP-2.8); OpenLDAP (libldap) so.2.0.200 (OLDAP-2.8); OpenSSL (libcrypto) so.3 (Apache-2.0); OpenSSL (libcrypto)  (Apache-2.0); OpenSSL (libssl) so.3 (Apache-2.0); Opus so.0.11.1 (BSD-3-Clause); PCRE so.1.2.0 (BSD-3-Clause); PCRE · libpcre2-8 so.0.7.1 (BSD-3-Clause); PostgreSQL client (libpq) so.5.18 (PostgreSQL); SVT-AV1 so.4.1.0 (BSD-3-Clause-Clear); x264 so.165 (GPL-2.0-or-later); x265 so.216 (GPL-2.0-or-later); x265 so.217 (GPL-2.0-or-later); XZ Utils (liblzma) so.5.8.4 (0BSD); Zstandard so.1.5.7 (BSD-3-Clause OR GPL-2.0-only)

**Model weights (7)**

bge-reranker-base BAAI/bge-reranker-base (MIT); firered-aed FireRedTeam/FireRedASR2-AED (Apache-2.0); glm-ocr ggml-org/GLM-OCR-GGUF (MIT); qwen3-asr-1.7b ggml-org/Qwen3-ASR-1.7B-GGUF (Apache-2.0); qwen3-vl-8b Qwen/Qwen3-VL-8B-Instruct-GGUF (Apache-2.0); qwen3.5-4b unsloth/Qwen3.5-4B-GGUF (Apache-2.0); whisper-large-v3-turbo dropbox-dash/faster-whisper-large-v3-turbo (MIT)

2 further permissively licensed (MIT / Apache-2.0) Python client libraries are not listed by name here; their full licence texts are inside the image in their `*.dist-info/` directories.

### Render container (lucia-render, optional)

**Self-built components (4)**

FFmpeg（自编） 9.0.2 (GPL-2.0-or-later); minizip-ng 4.2.2 (Zlib); nv-codec-headers 13.0.19.1 (MIT); OpenColorIO 2.6.0 (BSD-3-Clause)

**Debian packages (114)**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); base-files 13.8+deb13u7 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like and 1 more); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 5 more); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ and 12 more); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); intel-media-va-driver 25.2.3+dfsg1-1 (Expat AND BSD-3-clause); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD and 9 more); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libc6 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libdav1d7 1.5.1-1 (BSD-2-clause AND public-domain AND ISC and 1 more); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause and 5 more); libdebconfclient0 0.280 (BSD-2-Clause); libdrm-common 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libexpat1 2.9.0-1~deb13u1 (MIT); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ and 2 more); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgdbm6t64 1.24-2 (GPL-3+); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libhwy1t64 1.2.0-2+b2 (Apache-2.0); libigdgmm12 22.7.2+ds1-1 (Expat AND BSD-3-clause); libimath-3-1-29t64 3.1.12-1+b3 (imath); libjxl0.11 0.11.2-0.1~deb13u3 (BSD-3-clause-Google AND ISC-License); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD and 5 more); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause and 5 more); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libmp3lame0 3.100-6+b3 (GPL-1+ AND LGPL-2+ AND LGPL-2.1+ and 2 more); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libnuma1 2.0.19-1 (LGPL? AND GPL?); libopus0 1.5.2-2 (BSD-3-clause AND BSD-2-clause); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause and 1 more); libpystring0 1.1.4-2 (BSD-Modified); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsepol2 3.8.1-1 (LGPL-2.1+); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libsoxr0 0.1.3-4+b2 (LGPL-2.1+ AND permissive1 AND permissive2 and 1 more); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssl3t64 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libsvtav1enc2 2.3.0+dfsg-1 (LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause and 3 more); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libva-drm2 2.22.0-3 (Expat AND Expat-advertising AND other); libva2 2.22.0-3 (Expat AND Expat-advertising AND other); libvpl2 1:2.14.0-1+b1 (MIT); libvpx9 1.15.0-2.1+deb13u1 (BSD-3-Clause AND public-domain AND ISC); libx264-164 2:0.164.3108+git31e19f9-2+b1 (GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ and 4 more); libx265-215 4.1-2 (GPL-2+ AND LGPL-2.1+ AND Expat and 1 more); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyaml-cpp0.8 0.8.0+dfsg-7 (X11); libzimg2 3.0.5+ds1-1+b2 (WTFPL-2); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python packages (1)**

pip 25.0.1 (MIT)

### Render container, AMD graphics edition (lucia-render, optional)

**Self-built components (4)**

FFmpeg（自编） 9.0.2 (GPL-2.0-or-later); minizip-ng 4.2.2 (Zlib); nv-codec-headers 13.0.19.1 (MIT); OpenColorIO 2.6.0 (BSD-3-Clause)

**Debian packages (137)**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); base-files 13.8+deb13u7 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like and 1 more); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 5 more); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ and 12 more); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); grep 3.11-4 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); intel-media-va-driver 25.2.3+dfsg1-1 (Expat AND BSD-3-clause); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libbrotli1 1.1.0-2+deb13u1 (MIT); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD and 9 more); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libc6 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libdav1d7 1.5.1-1 (BSD-2-clause AND public-domain AND ISC and 1 more); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause and 5 more); libdebconfclient0 0.280 (BSD-2-Clause); libdrm-amdgpu1 2.4.124-2 (MIT?); libdrm-common 2.4.124-2 (MIT?); libdrm-intel1 2.4.124-2 (MIT?); libdrm2 2.4.124-2 (MIT?); libedit2 3.1-20250104-1 (BSD-3-clause); libelf1t64 0.192-4 (GPL-3+ AND LGPL-3+ or GPL-2+ AND LGPL-2.1+ and 2 more); libexpat1 2.9.0-1~deb13u1 (MIT); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ and 2 more); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgdbm6t64 1.24-2 (GPL-3+); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libgomp1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libhwy1t64 1.2.0-2+b2 (Apache-2.0); libigdgmm12 22.7.2+ds1-1 (Expat AND BSD-3-clause); libimath-3-1-29t64 3.1.12-1+b3 (imath); libjxl0.11 0.11.2-0.1~deb13u3 (BSD-3-clause-Google AND ISC-License); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); liblcms2-2 2.16-2+deb13u2 (MIT AND GPL-3 AND IJG); libllvm19 1:19.1.7-3+b1 (APACHE-2-LLVM-EXCEPTIONS AND MIT AND BSD-3-clause and 3 more); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD and 5 more); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause and 5 more); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libmp3lame0 3.100-6+b3 (GPL-1+ AND LGPL-2+ AND LGPL-2.1+ and 2 more); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libnuma1 2.0.19-1 (LGPL? AND GPL?); libopus0 1.5.2-2 (BSD-3-clause AND BSD-2-clause); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpciaccess0 0.17-3+b3 (MIT? AND MIT-like?); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause and 1 more); libpystring0 1.1.4-2 (BSD-Modified); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsensors-config 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more); libsensors5 1:3.6.2-2 (GPL-2+ AND GPL-2 AND LGPL-2.1+ and 1 more); libsepol2 3.8.1-1 (LGPL-2.1+); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libsoxr0 0.1.3-4+b2 (LGPL-2.1+ AND permissive1 AND permissive2 and 1 more); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssl3t64 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libsvtav1enc2 2.3.0+dfsg-1 (LGPL-2.1+ AND BSD-3-Clause-Clear AND BSD-2-clause and 3 more); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libva-drm2 2.22.0-3 (Expat AND Expat-advertising AND other); libva2 2.22.0-3 (Expat AND Expat-advertising AND other); libvpl2 1:2.14.0-1+b1 (MIT); libvpx9 1.15.0-2.1+deb13u1 (BSD-3-Clause AND public-domain AND ISC); libx11-6 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-data 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx11-xcb1 2:1.8.12-1 (MIT? AND MIT-like? AND BSD?); libx264-164 2:0.164.3108+git31e19f9-2+b1 (GPL-2+ AND GPL-2+ with other exception AND LGPL-2.1+ and 4 more); libx265-215 4.1-2 (GPL-2+ AND LGPL-2.1+ AND Expat and 1 more); libxau6 1:1.0.11-1 (MIT-like?); libxcb-dri3-0 1.17.0-2+b1 (MIT?); libxcb-present0 1.17.0-2+b1 (MIT?); libxcb-randr0 1.17.0-2+b1 (MIT?); libxcb-sync1 1.17.0-2+b1 (MIT?); libxcb-xfixes0 1.17.0-2+b1 (MIT?); libxcb1 1.17.0-2+b1 (MIT?); libxdmcp6 1:1.1.5-1 (MIT-like?); libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 (MIT-1 AND ISC); libxshmfence1 -1 (MIT-like?); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libyaml-cpp0.8 0.8.0+dfsg-7 (X11); libz3-4 4.13.3-1 (Expat); libzimg2 3.0.5+ds1-1+b2 (WTFPL-2); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mesa-libgallium 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT and 8 more); mesa-va-drivers 25.0.7-2+deb13u1 (GPL-2 AND GPL-1+ AND MIT and 8 more); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python packages (1)**

pip 25.0.1 (MIT)

### Compute environment (lucia-compute)

**Self-built components (1)**

GNU LibreDWG（dwg2dxf·自编） 0.14 (GPL-3.0-or-later)

**Debian packages (88)**

adduser 3.152 (GPL-2+); apt 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); base-files 13.8+deb13u7 (GPL-2+ AND verbatim); base-passwd 3.6.7 (GPL-2 AND public-domain); bash 5.2.37-2+b10 (GPL-3+ AND GPL-3+ with Bison exception AND BSD-4-clause-UC and MIT-like and 1 more); bsdutils 1:2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ca-certificates 20250419+deb13u1 (GPL-2+ AND MPL-2.0); coreutils 9.7-3 (GPL-3+ AND GPL-3+ and BSD-4-clause-UC AND GPL-3+ and ISC); dash 0.5.12-12 (BSD-3-Clause AND public-domain AND GPL-2+); debconf 1.5.91 (BSD-2-clause); debian-archive-keyring 2025.1 (GPL?); debianutils 5.23.2 (GPL-2+ AND public-domain AND SMAIL-GPL); diffutils 1:3.10-4 (GPL-3+ AND GPL-2+ AND LGPL-2.1+ and 5 more); dpkg 1.22.22 (GPL-2+ AND public-domain-s-s-d); findutils 4.10.0-3 (GPL-3+ AND GPL-2+ AND GFDL-NIV-1.3+ or GFDL-NIV-1.3+ and 12 more); gcc-14-base 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); grep 3.11-4 (GPL-3+); grep 3.11-4+b1 (GPL-3+); gzip 1.13-1+deb13u1 (GPL-3+ AND GFDL-1.3+-no-invariant AND FSF-manpages); hostname 3.25 (GPL-2); init-system-helpers 1.69~deb13u1 (BSD-3-clause AND GPL-2+); libacl1 2.3.2-2+b1 (GPL-2+ AND LGPL-2+); libapt-pkg7.0 3.0.4 (GPL-2+ AND GPL-2+ and curl AND BSD-3-clause and 1 more); libattr1 1:2.5.2-3 (GPL-2+ AND LGPL-2+); libaudit-common 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libaudit1 1:4.0.2-2+deb13u1 (GPL-2 AND LGPL-2.1); libblkid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libbsd0 0.12.2-2 (BSD-3-clause AND BSD-3-clause-Regents AND BSD-3-clause-Regents and BSD-2-clause-NetBSD and 9 more); libbz2-1.0 1.0.8-6 (BSD-variant); libc-bin 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libc6 2.41-12+deb13u4 (GPL-2+ AND LGPL-2.1+ and GPL-2 AND GPL-3+ and 34 more); libcap-ng0 0.8.5-4+b1 (LGPL-2.1+ AND GPL-2+); libcap2 1:2.75-10+deb13u1+b3 (BSD-3-clause or GPL-2); libcrypt1 1:4.4.38-1 (LGPL? AND public-domain?); libdb5.3t64 5.3.28+dfsg2-9 (GPL-3 AND GPL or Artistic AND Sleepycat and BSD-3-clause and 5 more); libdebconfclient0 0.280 (BSD-2-Clause); libffi8 3.4.8-2 (GPL-2+ AND GPL-3+ AND MPL-1.1 or GPL-2+ or LGPL-2.1+ and 2 more); libgcc-s1 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libgdbm6t64 1.24-2 (GPL-3+); libgmp10 2:6.3.0+dfsg-3 (GPL-2+ or LGPL-3+ AND GPL-3+ AND GPL-3+ with Bison exception); libhogweed6t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); liblastlog2-2 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); liblz4-1 1.10.0-4 (GPL-2+ AND BSD-2-clause); liblzma5 5.8.1-1+deb13u2 (GPL-2+ AND LGPL-2.1+ AND 0BSD and 5 more); libmd0 1.1.0-2+b1 (BSD-3-clause AND BSD-3-clause-Aaron-D-Gifford AND BSD-2-clause and 5 more); libmount1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libncursesw6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libnettle8t64 3.10.1-1 (GPL-2+ AND LGPL-3+ or GPL-2+ AND LGPL-2+ and 1 more); libpam-modules 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-modules-bin 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam-runtime 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpam0g 1.7.0-5 (GPL-2+ AND GPL-3+ with Bison exception AND LGPL-2+ and 4 more); libpcre2-8-0 10.46-1~deb13u3 (BSD-3-clause-Cambridge with BINARY LIBRARY-LIKE PACKAGES exception AND BSD-3-clause AND BSD-2-clause and 1 more); libreadline8t64 8.2-6 (GPL-3+ AND ISC-no-attribution); libseccomp2 2.6.0-2 (LGPL-2.1); libselinux1 3.8.1-1 (public-domain AND GPL-2); libsemanage-common 3.8.1-1 (LGPL-2.1+); libsemanage2 3.8.1-1 (LGPL-2.1+); libsepol2 3.8.1-1 (LGPL-2.1+); libsmartcols1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libsqlite3-0 3.46.1-7+deb13u2 (public-domain); libssl3t64 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); libstdc++6 14.2.0-19 (LGPL? AND GPL with runtime exception? AND Artistic? and 4 more); libsystemd0 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libtinfo6 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); libudev1 257.13-1~deb13u1 (GPL-2+ AND LGPL-2.1+ AND GPL-2 with Linux-syscall-note exception and 3 more); libuuid1 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); libxxhash0 0.8.3-2 (BSD-2-clause AND GPL-2+); libzstd1 1.5.7+dfsg-1 (BSD-3-clause or GPL-2 AND zlib AND Expat); login 1:4.16.0-2+really2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); login.defs 1:4.17.4-2 (BSD-3-clause AND GPL-2+); mawk 1.3.4.20250131-1 (GPL-2.0-only AND CC-BY-3.0); mount 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); ncurses-base 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); ncurses-bin 6.5+20250216-2 (MIT/X11 AND BSD-3-clause); netbase 6.5 (GPL-2); openssl 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); openssl-provider-legacy 3.5.7-1~deb13u3 (Apache-2.0 AND Artistic or GPL-1+); passwd 1:4.17.4-2 (BSD-3-clause AND GPL-2+); perl-base 5.40.1-6+deb13u1 (DONT-CHANGE-THE-GPL AND GPL-3+-WITH-BISON-EXCEPTION AND GPL-1+ or Artistic and 21 more); readline-common 8.2-6 (GPL-3+ AND ISC-no-attribution); sed 4.9-2+deb13u1 (GPL-3+ AND GPL-3+ and ISC); sqv -3+b2 (LGPL-2.0-or-later); sysvinit-utils 3.14-4 (GPL-2.0+ AND GPL-3.0 AND GPL-2.0); tar 1.35+dfsg-3.1 (GPL-3+ AND GPL-3+ with Bison exception AND LGPL-2.1+); tzdata 2026f-0+deb13u1 (public-domain); util-linux 2.41.5-0+deb13u1 (GPL-2+ AND GPL-2 AND GPL-3+ and 11 more); zlib1g 1:1.3.dfsg+really-1+deb13u1 (Zlib)

**Python packages (49)**

cffi 2.0.0 (MIT); charset-normalizer 3.4.7 (MIT); chinesecalendar 1.12.1 (MIT); cloudpickle 3.1.2 (BSD-3-Clause); contourpy 1.4.0 (BSD-3-Clause); cpca 0.5.5 (MIT); cryptography 50.0.0 (Apache-2.0 OR BSD-3-Clause); cycler 0.12.1 (BSD License); duckdb 1.5.6 (MIT License); et_xmlfile 2.0.0 (MIT); ezdxf 1.4.5 (MIT License); fonttools 4.63.0 (MIT); formulaic 1.2.2 (MIT); holidays 0.108 (MIT); interface_meta 2.0.1 (MIT); joblib 1.6.0 (BSD-3-Clause); kiwisolver 1.5.1 (BSD License); lxml 6.1.1 (BSD-3-Clause); matplotlib 3.11.2 (Matplotlib License (PSF-based)); narwhals 2.28.0 (MIT); networkx 3.6.1 (BSD-3-Clause); numpy 2.5.4 (BSD-3-Clause AND 0BSD AND MIT and 2 more); openpyxl 3.1.5 (MIT); packaging 26.2 (Apache-2.0 OR BSD-2-Clause); pandas 3.1.1 (BSD-3-Clause); patsy 1.0.3 (2-clause BSD); pdfminer.six 20260107 (MIT); pdfplumber 0.11.10 (MIT License); pillow 13.0.0 (MIT-CMU); pyahocorasick 2.3.1 (BSD-3-Clause and Public-Domain); pycparser 3.0 (BSD-3-Clause); pyparsing 3.3.2 (MIT); pypdf 6.21.4 (BSD-3-Clause); pypdfium2 5.14.0 (BSD-3-Clause, Apache-2.0, dependency licenses); pypinyin 0.55.0 (MIT); python-calamine 0.9.1 (MIT); python-dateutil 2.9.0.post0 (Apache-2.0 OR BSD-3-Clause); python-docx 1.2.0 (MIT); RapidFuzz 3.14.6 (MIT); rjieba 0.2.2 (MIT); scikit-learn 1.9.1 (BSD-3-Clause); scipy 1.18.1 (BSD License); six 1.17.0 (MIT); statsmodels 0.15.0 (BSD-3-Clause); threadpoolctl 3.8.0 (BSD-3-Clause); typing_extensions 4.15.0 (PSF-2.0); tzdata 2026.6 (Apache-2.0); wrapt 2.5.2 (BSD-2-Clause); xlrd 2.0.2 (BSD)

**Libraries bundled in Python wheels (25)**

Brotli · libbrotlicommon so.1.2.0 (MIT); Brotli · libbrotlidec so.1.2.0 (MIT); FreeType so.6.20.6 (FTL OR GPL-2.0-or-later); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC Fortran runtime (libgfortran) so.5.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC libquadmath so.0.0.0 (LGPL-2.1-or-later); GCC OpenMP runtime (libgomp) so.1.0.0 (GPL-3.0-or-later WITH GCC-exception-3.1); HarfBuzz so.0.61450.0 (MIT); libavif so.16.4.2 (BSD-2-Clause); libjpeg-turbo so.62.4.0 (IJG AND BSD-3-Clause AND Zlib); libpng · libpng16 so.16.58.0 (Libpng-2.0); LibTIFF so.6.3.0 (libtiff); libwebp so.7.2.0 (BSD-3-Clause); libwebp (sharpyuv) so.0.1.2 (BSD-3-Clause); libwebp · libwebpdemux so.2.0.17 (BSD-3-Clause); libwebp · libwebpmux so.3.1.2 (BSD-3-Clause); libXau so.6.0.0 (MIT); libxcb so.1.1.0 (MIT); Little CMS so.2.0.19 (MIT); OpenBLAS  (BSD-3-Clause); OpenBLAS · libscipy_openblas64_  (BSD-3-Clause); OpenJPEG so.2.5.4 (BSD-2-Clause); XZ Utils (liblzma) so.5.8.4 (0BSD); Zstandard so.1.5.7 (BSD-3-Clause OR GPL-2.0-only)

**Fonts (2)**

DejaVu Sans  (Bitstream-Vera AND public-domain); Droid Sans Fallback  (Apache-2.0)

### Third-party programs shipped in the installation kit

**Bundled programs (3)**

cloudflared 出厂时下载的最新版 (Apache-2.0); PostgreSQL 16.16 (PostgreSQL); Valkey 9.1.2 (BSD-3-Clause)

**Alpine packages (49)**

alpine-baselayout 3.7.2-r1 (GPL-2.0-only); alpine-baselayout-data 3.7.2-r1 (GPL-2.0-only); alpine-keys 2.6-r0 (MIT); alpine-release 3.24.4-r0 (MIT); apk-tools 3.0.9-r0 (GPL-2.0-only); bash 5.3.9-r1 (GPL-3.0-or-later); busybox 1.37.0-r31 (GPL-2.0-only); busybox-binsh 1.37.0-r31 (GPL-2.0-only); ca-certificates-bundle 20261020-r0 (MPL-2.0 AND MIT); gdbm 1.26-r0 (GPL-3.0-or-later); icu-data-full 78.1-r0 (ICU); icu-libs 78.1-r0 (ICU); keyutils-libs 1.6.3-r4 (GPL-2.0-or-later AND LGPL-2.0-or-later); krb5-conf 1.0-r2 (MIT); krb5-libs 1.22.3-r0 (MIT); libapk 3.0.9-r0 (GPL-2.0-only); libcap-ng 0.8.5-r2 (GPL-2.0-or-later AND LGPL-2.1-or-later); libcom_err 1.47.4-r0 (GPL-2.0-or-later AND LGPL-2.0-or-later AND BSD-3-Clause and 1 more); libcrypto3 3.5.9-r0 (Apache-2.0); libeconf 0.8.3-r0 (MIT); libedit 20260508.3.1-r1 (BSD-3-Clause); libffi 3.5.2-r1 (MIT); libgcc 15.2.0-r5 (GPL-2.0-or-later AND LGPL-2.1-or-later); libldap 2.6.15-r0 (OLDAP-2.8); libncursesw 6.6_p20260516-r0 (X11); libsasl 2.1.28-r9 (BSD-3-Clause-Attribution AND BSD-4-Clause); libssl3 3.5.9-r0 (Apache-2.0); libstdc++ 15.2.0-r5 (GPL-2.0-or-later AND LGPL-2.1-or-later); libuuid 2.42.3-r1 (BSD-3-Clause); libverto 0.3.2-r2 (MIT); libxml2 2.13.9-r2 (MIT); libxslt 1.1.43-r4 (X11); llvm21-libs 21.1.8-r1 (Apache-2.0); lz4-libs 1.10.0-r1 (BSD-2-Clause AND GPL-2.0-or-later); musl 1.2.6-r3 (MIT); musl-utils 1.2.6-r3 (MIT AND BSD-2-Clause AND GPL-2.0-or-later); ncurses-terminfo-base 6.6_p20260516-r0 (X11); nss_wrapper 1.1.12-r1 (BSD-3-Clause); openssl 3.5.8-r0 (Apache-2.0); readline 8.3.3-r1 (GPL-3.0-or-later); scanelf -r1 (GPL-2.0-only); setpriv 2.42.3-r1 (GPL-2.0-or-later); ssl_client 1.37.0-r31 (GPL-2.0-only); tini 0.19.0-r3 (MIT); tzdata 2026f-r0 (Public-Domain); xz-libs 5.8.4-r0 (GPL-2.0-or-later AND LGPL-2.1-or-later AND 0BSD and 1 more); zlib 1.4-r0 (Zlib); zstd 1.5.7-r2 (BSD-3-Clause OR GPL-2.0-or-later); zstd-libs 1.5.7-r2 (BSD-3-Clause OR GPL-2.0-or-later)

### Desktop app and web front end

**Runtimes (3)**

Chromium（Electron 内置） 152.0.7977.169 (BSD-3-Clause AND LGPL-2.1-or-later); Electron 44.10.0 (MIT); Node.js（Electron 内置） 24.22.1 (MIT)

**Bundled programs (1)**

NSIS 安装程序  (Zlib)

**Chromium third-party components (with obligations) (32)**

AXE-CORE Accessibility Audit 152.0.7977.169 (MPL-2.0); Braille Translation Library 152.0.7977.169 (LGPL); CF 152.0.7977.169 (APSL-2.0); Checker Qual 152.0.7977.169 (GPL-2.0 WITH Classpath-exception-2.0); Darwin 152.0.7977.169 (APSL-2.0); Darwin configd 152.0.7977.169 (APSL-2.0); Eigen 152.0.7977.169 (MPL-2.0); ffmpeg 152.0.7977.169 (LGPL); glibc 152.0.7977.169 (LGPL); gtk 152.0.7977.169 (LGPL); hunspell 152.0.7977.169 (MPL-2.0); ISimpleDOM COM interfaces for accessibility 152.0.7977.169 (LGPL); libbrlapi 152.0.7977.169 (LGPL); libsecret 152.0.7977.169 (LGPL); libusbx 152.0.7977.169 (LGPL); Mozilla Personal Security Manager 152.0.7977.169 (MPL-2.0); Mozilla Windows Cert code 152.0.7977.169 (LGPL); Netscape Portable Runtime (NSPR) 152.0.7977.169 (MPL-2.0); plasma-wayland-protocols 152.0.7977.169 (LGPL); Speech Dispatcher 152.0.7977.169 (LGPL); symphonia 152.0.7977.169 (MPL-2.0); symphonia-bundle-flac 152.0.7977.169 (MPL-2.0); symphonia-bundle-mp3 152.0.7977.169 (MPL-2.0); symphonia-codec-pcm 152.0.7977.169 (MPL-2.0); symphonia-codec-vorbis 152.0.7977.169 (MPL-2.0); symphonia-common 152.0.7977.169 (MPL-2.0); symphonia-core 152.0.7977.169 (MPL-2.0); symphonia-metadata 152.0.7977.169 (MPL-2.0); url_parse 152.0.7977.169 (LGPL); v4l-utils 152.0.7977.169 (LGPL); WebKit 152.0.7977.169 (LGPL); xnu 152.0.7977.169 (APSL-2.0)

**Front-end dependencies (npm) (86)**

@babel/runtime 7.29.7 (MIT); @dimforge/rapier3d-compat 0.12.0 (Apache-2.0); @mediapipe/tasks-vision 0.10.17 (Apache-2.0); @monogrid/gainmap-js 3.4.0 (MIT); @react-three/drei 10.7.7 (MIT); @react-three/fiber 9.6.1 (MIT); @react-three/postprocessing 3.0.4 (MIT); @tweenjs/tween.js 23.1.3 (MIT); @types/draco3d 1.4.10 (MIT); @types/offscreencanvas 2019.7.3 (MIT); @types/react 19.2.15 (MIT); @types/react-reconciler 0.28.9 (MIT); @types/stats.js 0.17.4 (MIT); @types/three 0.184.1 (MIT); @types/webxr 0.5.24 (MIT); @use-gesture/core 10.3.1 (MIT); @use-gesture/react 10.3.1 (MIT); argparse 2.0.1 (Python-2.0); base64-js 1.5.1 (MIT); bidi-js 1.0.3 (MIT); buffer 6.0.3 (MIT); builder-util-runtime 9.7.0 (MIT); camera-controls 3.1.2 (MIT); cross-env 7.0.3 (MIT); cross-spawn 7.0.6 (MIT); csstype 3.2.3 (MIT); debug 4.4.3 (MIT); detect-gpu 5.0.70 (MIT); draco3d 1.5.7 (Apache-2.0); electron-updater 6.8.11 (MIT); fflate 0.8.3 (MIT); fflate 0.6.11 (MIT); fs-extra 10.1.0 (MIT); glsl-noise 0.0.0 (MIT); graceful-fs 4.2.11 (ISC); hls.js 1.6.16 (Apache-2.0); ieee754 1.2.1 (BSD-3-Clause); immediate 3.0.6 (MIT); is-promise 2.2.2 (MIT); isexe 2.0.0 (ISC); its-fine 2.0.0 (MIT); js-yaml 4.3.2 (MIT); jsonfile 6.2.1 (MIT); lazy-val 1.0.5 (MIT); lie 3.3.0 (MIT); lodash.escaperegexp 4.1.2 (MIT); lodash.isequal 4.5.0 (MIT); maath 0.6.0 (MIT); maath 0.10.8 (MIT); meshline 3.3.1 (MIT); meshoptimizer 1.1.1 (MIT); ms 2.1.3 (MIT); n8ao 1.10.2 (ISC); path-key 3.1.1 (MIT); postprocessing 6.39.1 (Zlib); potpack 1.0.2 (ISC); promise-worker-transferable 1.0.4 (Apache-2.0); react 19.2.6 (MIT); react-dom 19.2.6 (MIT); react-use-measure 2.1.7 (MIT); require-from-string 2.0.2 (MIT); sax 1.6.0 (BlueOak-1.0.0); scheduler 0.27.0 (MIT); semver 7.7.4 (ISC); shebang-command 2.0.0 (MIT); shebang-regex 3.0.0 (MIT); stats-gl 2.4.2 (MIT); stats.js 0.17.0 (MIT); suspend-react 0.1.3 (MIT); three 0.184.0 (MIT); three 0.170.0 (MIT); three-mesh-bvh 0.8.3 (MIT); three-stdlib 2.36.1 (MIT); tiny-typed-emitter 2.1.0 (MIT); troika-three-text 0.52.4 (MIT); troika-three-utils 0.52.4 (MIT); troika-worker-utils 0.52.0 (MIT); tunnel-rat 0.1.2 (MIT); universalify 2.0.1 (MIT); use-sync-external-store 1.6.0 (MIT); utility-types 3.11.0 (MIT); webgl-constants 1.1.1 (MIT); webgl-sdf-generator 1.1.1 (MIT); which 2.0.2 (ISC); zustand 5.0.14 (MIT); zustand 4.5.7 (MIT)

**Fonts (4)**

@fontsource/fraunces 5.2.9 (OFL-1.1); @fontsource/hanken-grotesk 5.2.8 (OFL-1.1); @fontsource/ibm-plex-mono 5.2.7 (OFL-1.1); @fontsource/inter 5.3.0 (OFL-1.1)

**Data and assets (1)**

Noto Animated Emoji  (CC-BY-4.0)

## 4. Licence texts

Full texts of the common licences are in the installation kit under `legal/licenses/`; official locations:

- GNU General Public License v1: `legal/licenses/GPL-1.txt` · https://www.gnu.org/licenses/old-licenses/gpl-1.0.html
- GNU General Public License v2: `legal/licenses/GPL-2.txt` · https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
- GNU General Public License v3: `legal/licenses/GPL-3.txt` · https://www.gnu.org/licenses/gpl-3.0.html
- GNU Lesser General Public License v2.1: `legal/licenses/LGPL-2.1.txt` · https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html
- GNU Lesser General Public License v3: `legal/licenses/LGPL-3.txt` · https://www.gnu.org/licenses/lgpl-3.0.html
- Mozilla Public License 2.0: `legal/licenses/MPL-2.0.txt` · https://www.mozilla.org/MPL/2.0/
- Apache License 2.0: `legal/licenses/Apache-2.0.txt` · https://www.apache.org/licenses/LICENSE-2.0
- Artistic License (Perl): `legal/licenses/Artistic.txt` · https://dev.perl.org/licenses/artistic.html
- Creative Commons Attribution 4.0: `legal/licenses/CC-BY-4.0.txt` · https://creativecommons.org/licenses/by/4.0/legalcode
- SIL Open Font License 1.1: `legal/licenses/OFL-1.1.txt` · https://openfontlicense.org/open-font-license-official-text/
- Desktop app: the Electron licence is `LICENSE.electron.txt` and the Chromium third-party licences are `LICENSES.chromium.html` in the installation directory (also reachable from Open-Source Licences inside the app).
- Render container and main service image: licences, build configuration and complete source of the self-built FFmpeg are inside the image under `/opt/lucia-ffmpeg/share/lucia-render/` (see SOURCE.md there).

## 5. Acknowledgements and attributions

- Portions of this software are copyright © The FreeType Project (www.freetype.org). All rights reserved.
- This software is based in part on the work of the Independent JPEG Group.
- ExifTool © Phil Harvey, used under the Artistic License ("Artistic or GPL-1+", same terms as Perl), invoked as a separate process, unmodified.
- ExifTool's Geolocation.dat contains data from GeoNames (www.geonames.org), licensed under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/).
- Noto Animated Emoji © Google LLC, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/); resized to 160 × 160 px and re-encoded as WebP.
- PDFium © The PDFium Authors (BSD-3-Clause / Apache-2.0), bundled in pypdfium2.
- Droid Sans Fallback © Google Inc. (Apache-2.0); DejaVu fonts © Bitstream / DejaVu authors (Bitstream Vera License).
