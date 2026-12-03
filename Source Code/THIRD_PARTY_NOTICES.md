# Third-party code and art in the Toy Story 2 Archipelago world

The BizHawk connector script (`ts2.lua`) bundles three pieces of outside code
so it can be loaded from any folder. The Toy Story 2 tracking logic in Part 1
of that script is original to this project.

| Component | Author | License | Where it is in `ts2.lua` |
|---|---|---|---|
| Archipelago generic BizHawk connector (`connector_bizhawk_generic.lua`) | Zunawe | MIT | Part 2 (full notice inline) |
| `json.lua` | rxi | MIT | `package.preload["json"]` |
| `lbase64` (modified to work on byte lists, as in Archipelago's own copy) | Ilya Kolbin | MIT or Public Domain (Unlicense), at the user's choice | `package.preload["base64"]` |

Sources:
- https://github.com/ArchipelagoMW/Archipelago (`data/lua/`)
- https://github.com/rxi/json.lua
- https://github.com/iskolbin/lbase64

---

## Archipelago generic BizHawk connector

```
Copyright (c) 2023 Zunawe

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## json.lua

```
Copyright (c) 2015 rxi

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies
of the Software, and to permit persons to whom the Software is furnished to do
so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## lbase64

Dual-licensed by its author (Copyright (c) 2018 Ilya Kolbin): MIT, or
released into the public domain under the Unlicense, at the user's choice.
No notice is required under the public-domain option; this entry is credit.

## Archipelago logo

The client logo (`TS2_Client_Logo.png`) is built from the Archipelago logo.

The Archipelago Logo is (c) 2022 by Krista Corkos and Christopher Wilson and is
licensed under Attribution-NonCommercial 4.0 International (CC BY-NC 4.0).
https://creativecommons.org/licenses/by-nc/4.0/

Modified for this project (Toy Story ball stars and a TS2 wordmark added).

---

## The PC version's add-ons (not bundled)

None of these are in the apworld. When a player's game folder doesn't have them, the
Toy Story 2 Client downloads them, unmodified, from each project's own official
releases (see `pc_launcher.py`), and only the files listed are copied into the game
folder.

| Component | Author | License | Downloaded from |
|---|---|---|---|
| ToyStory2Fix (`dsound.dll`, `dsound.ini`, `scripts/ToyStory2Fix.asi`, `scripts/ToyStory2Fix.ini`) | RibShark; AndetSTK's fork; maintained by cheeseandcereal | GPL-3.0 | https://github.com/cheeseandcereal/ToyStory2Fix/releases |
| DxWrapper (ToyStory2Fix's `dsound.dll`, its plugin loader) | Elisha Riedlinger | zlib | part of the ToyStory2Fix release |
| WidescreenFixesPack code (in ToyStory2Fix) | ThirteenAG | MIT | part of the ToyStory2Fix release |
| dgVoodoo2 (`MS/x86/DDraw.dll`, `MS/x86/D3DImm.dll`, `dgVoodoo.conf`, `dgVoodooCpl.exe`) | Dege | Freeware; see its redistribution rules | https://github.com/dege-diosg/dgVoodoo2/releases |
| ToyStory2AP, the PC Archipelago plugin | cheeseandcereal | see its repository | https://github.com/woodys-workshop/ArchipelagoToyStory2PC/releases |

Notes:
- ToyStory2Fix's own `LICENSE.MD`, shipped in its releases, carries the full GPL-3.0,
  DxWrapper and WidescreenFixesPack notices.
- dgVoodoo2's terms are in Dege's readme ("Redistribution rights"):
  http://dege.fw.hu/dgVoodoo2/ReadmeGeneral/ . A game mod may use unmodified
  individual dgVoodoo files; dgVoodoo is never re-hosted or bundled by this project.
