# Emperor Workbench

Emperor Workbench is a local web app for running and visualizing models created
with [Emperor](https://github.com/InkRavenMedia/emperor).

## Quick start

Run these commands from the root of your configured Emperor project.

```bash
mise run workbench:install
./apps/workbench/run start
```

On Windows, use `.\apps\workbench\run.cmd start` to start the app.
Replace `start` with `stop` to shut it down.

Open [Workbench](http://127.0.0.1:9000/). Select a preset in **Model** to explore
its architecture, start a run in **Training**, and compare results in **Logs**.

[MIT license](LICENSE)
