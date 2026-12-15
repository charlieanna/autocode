// Custom TestsStream reporter: https://nodejs.org/api/test.html#custom-reporters
// Keep stdout out of the proof channel. A footer is written only after the stream ends.
const path = require('node:path');
module.exports = async function* (source) {
  yield JSON.stringify({protocol: 'autocode-node-tests', version: 1}) + '\n';
  for await (const {type, data} of source) {
    let row;
    if (['test:start', 'test:pass', 'test:fail'].includes(type)) {
      const file = typeof data.file === 'string' ? path.relative(process.cwd(), data.file).split(path.sep).join('/') : null;
      row = {type: type.slice(5), file, name: data.name, nesting: data.nesting,
        line: data.line, column: data.column};
      if (type !== 'test:start') {
        const details = data.details;
        const testType = details && typeof details === 'object' && !Array.isArray(details) && details.type === undefined
          ? 'test' : details?.type;
        const errObj = details?.error;
        const errMsg = [errObj?.code, errObj?.message, errObj?.cause?.code, errObj?.cause?.message]
          .filter(x => typeof x === 'string' && x.length > 0).join(': ');
        Object.assign(row, {test_type: testType, skip: !!data.skip, todo: !!data.todo,
          failure_type: errObj?.failureType,
          error_message: errMsg || undefined,
          file_wrapper: data.line === 1 && data.column === 1 && typeof data.name === 'string'
            && path.resolve(data.name) === path.resolve(data.file || '')});
      }
    } else if (type === 'test:summary' && !data.file) {
      row = {type: 'summary', counts: data.counts};
    }
    if (row) yield JSON.stringify(row) + '\n';
  }
  yield JSON.stringify({type: 'end'}) + '\n';
};
