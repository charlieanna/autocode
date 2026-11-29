const path = require('node:path');

async function vscodeExecutable({
  installed = process.env.AUTOCODE_VSCODE_EXECUTABLE,
  download = (options) => require('@vscode/test-electron').downloadAndUnzipVSCode(options),
} = {}) {
  if (installed) return installed;
  const options = { version: '1.147.0', cachePath: path.resolve(__dirname, '../../.vscode-test') };
  try {
    return await download(options);
  } catch (first) {
    console.warn(`Retrying VS Code ${options.version} setup after: ${first.message}`);
    return download(options);
  }
}

module.exports = { vscodeExecutable };
