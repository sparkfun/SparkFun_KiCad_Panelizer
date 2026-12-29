# SparkFun PCB Panelizer plugin for KiCad

This plugin converts a single PCB into a panel of multiple PCBs, separated by v-score grooves.

![Panelizer](./img/panelizer.png)

We've tried to keep this panelizer simple and easy-to-use, while also including all of the features of the original [SparkFun Panelizer for Eagle](https://github.com/sparkfun/SparkFun_Eagle_Settings/blob/main/ulp/SparkFun-Panelizer.ulp). If you need a more comprehensive panelizer which supports tabs, rounded corners, mouse-bites and a whole bunch of other features, please check out [Jan Mrázek (@yaqwsx)](https://github.com/yaqwsx)'s [KiKit](https://github.com/yaqwsx/KiKit).

## How the Boards are Joined

From v1.5.0, the panel is a true one-piece panel:

* Where a v-score runs between two boards, or between a board and a rail, the panelizer removes the straight edge cuts on both sides of the v-score and joins the ends with short edge cuts which cross the v-score at right angles. The boards no longer 'float' within the panel.
* Anything which isn't a straight edge on both sides of the v-score is left alone. Rounded corners, chamfers and notches are still routed: the edge cuts form a small cut-out which spans the v-score.
* If you specify horizontal or vertical gaps, each gap has its own continuous edge cut.
* A board needs a straight edge along the v-score to be joined. If your panel ends up in separate pieces - because the boards are circular, for example - you will see a warning in `panelizer.log`.

Each copy of the board has its own unique net names and part references. The boards are numbered from 1, left to right and then bottom to top:

* Nets are given a prefix: `GND` becomes `PCB1_GND`, `PCB2_GND`, etc. (It is a prefix, not a suffix, because KiCad looks at the end of the name to identify differential pairs.) The net classes are updated to match.
* References are given a suffix: `R1` becomes `R1_PCB1`, `R1_PCB2`, etc. These are what you will see in the panel BOM and position files. The silkscreen does not change: it still shows `R1`.
* If you would prefer to keep the original names, run the panelizer in the Command Prompt and use `--renameref {orig}` and / or `--renamenet {orig}`.

The panelizer also adds a rule area along each v-score. These keep zone fills away from the v-score if you refill the zones on the panel. They have no effect on the Gerber files. The width of the rule area is defined by the `m_CopperEdgeClearance` setting. Please check the `Copper to edge clearance` setting in Board Setup \ Design Rules \ Constraints. Change this on your original board, before you panelize it. JLCPCB will accept 0.20mm.

If a zone extends beyond the edge of the board, it is cropped to the size of the board.

If the panel has rails, small silkscreen triangles are added to the four corners. JLCPCB appear to calculate the panel size from the extremes of the copper and silkscreen, not the edge cuts. The triangles ensure the size is correct.

## Installation and Usage

Open the KiCad Plugin and Content Manager (PCM) from the main window and filter for `SparkFun Panelizer`.

To install manually, open the [GitHub Repo Releases page](https://github.com/sparkfun/SparkFun_KiCad_Panelizer/releases) and download the `SparkFunKiCadPanelizer-pcm.zip` file attached to the latest release. Then use the PCM _**Install from File...**_ option and select the .zip file to install it. For best results, **Uninstall** the previous version first, **Apply Pending Changes**, and then **Install from File...**.

![Install manually](./img/install_from_file.png)

The panelizer plugin runs inside the KiCad PCB Editor window. (Although you can run the panelizer in a Command Prompt too. See [below](#how-it-works) for details.)

Click the four flame panelizer icon to open the panelizer GUI:

![Open panelizer](./img/run_panelizer.png)

We have deliberately kept the GUI options as simple as possible. (More options are available in the Command Prompt).

* Select your units: inches or mm. The panel size and gap settings are defined using these units.
* Set your preferred panel size in X and Y. You can instruct the panelizer to make the panel smaller or larger than the defined size. We usually want the panel to be smaller than 5.5" x 7.5" for our Pick and Place machine. But larger-than is handy if you are creating a panel containing a single PCB. Set the panel size to (e.g.) 1" x 1", and select larger-than.
* You can add vertical or horizontal gaps between columns or rows of boards. This is handy if you have overhanging components - like USB-C connectors.
* If you are designing a M.2 card - like our MicroMod Processor Boards and Function Boards - select the exposed edge option. The panelizer will create a panel with one or two rows of PCBs depending on the panel size. For two-row, the top row is automatically rotated by 180 degrees to expose the PCB 'bottom' edge.
* From v1.1.0, you can use the V-Score page to set the layer for the v-score lines and text. Previously this was hard-coded to `User.Comments`. From v1.1.0, you can select an alternate layer (e.g. `User.1`) if `User.Comments` already has text on it. Select the same layer when running the [CAMmer](https://github.com/sparkfun/SparkFun_KiCad_CAMmer).

Click **Panelize** to panelize the board. A progress bar shows how far it has got. Most of the time is spent filling the zones.

![Run panelizer](./img/run_panelizer_2.png)

The panel is automatically saved to a sub-folder called `Production` and has "panelized" included in the file name. KiCad will save it as a separate project, with its own separate backups. Remember to re-open your original PCB afterwards.

The panelizer settings are saved in a file called `panel_config.json` so they can be reused.

SparkFun ordering instructions are saved in `ordering_instructions.txt`. These are generated from the logos and text found in the PCB drawing.

`panelizer.log` contains useful diagnostic information. If the PCB fails to panelize, you will find the reason why in `panelizer.log`.

## License and Credits

The code for this plugin is licensed under the MIT license. Please see `LICENSE` for more info.

`panelizer.py` is based heavily on [Simon John (@sej7278)](https://github.com/sej7278/kicad-panelizer)'s version of [Willem Hillier (@willemcvu)'s kicad-panelizer](https://github.com/willemcvu/kicad-panelizer).

The [wxFormBuilder](https://github.com/wxFormBuilder/wxFormBuilder/releases) `text_dialog.fbp` and associated code is based on [Greg Davill (@gregdavill)](https://github.com/gregdavill)'s [KiBuzzard](https://github.com/gregdavill/KiBuzzard).

## How It Works

The plugin GUI itself is designed with [wxFormBuilder](https://github.com/wxFormBuilder/wxFormBuilder/releases) and stored in `text_dialog.fbp`.
`pcm/build.py` automatically converts it into `./SparkFunKiCadPanelizer/dialog/dialog_text_base.py`, using `pcm/fbp_to_python.py`. You only need wxFormBuilder (3.10) if you want to edit the design. If you use a widget or setting which `fbp_to_python.py` does not support, the build will stop and tell you which one. In that case, either add support for it, or copy and paste the wx Python code from wxFormBuilder into `dialog_text_base.py` and run `python build.py --skip-dialog`.

`.github/workflows/build_asset_release.yml` generates the .zip file containing the plugin Python code (`./plugins`), icon (`./resources`) and the Plugin and Content Manager (PCM) `metadata.json`. The workflow automatically attaches the zip file to each release as an asset. Edit `./SparkFunKiCadPanelizer/resource/_version.py` first and update the version number. `build.py` is called by the workflow, copies `metadata_template.json` into `metadata.json` and then updates it with the correct version and download URL. The version number is also added to the .zip filename. The PCM should automatically download and install new versions of the panelizer for you.

You can run the panelizer stand-alone if you want to. Open a **KiCad Command Prompt**. On Windows, you will find this in `Start Menu / All Apps / KiCad`. cd to the `SparkFun_KiCad_Panelizer\SparkFunKiCadPanelizer\panelizer` directory. `python panelizer.py` will show the help for the arguments. When you run the panelizer plugin in KiCad, it will panelize whichever PCB is currently open and save the panel into a copy with the suffix **_panelized.kicad_pcb**. When running the panelizer stand-alone, you need to provide the path `-p` to the PCB to be panelized. But again the panel is saved as a separate copy.

- Your friends at SparkFun

