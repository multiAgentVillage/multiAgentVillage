import {build} from 'vite';
const name=process.argv[2];
if(!['before','after','qa','qa2','qa3'].includes(name)) throw Error('Use before, after, qa, qa2 or qa3');
await build({build:{outDir:'test-results/'+name,rollupOptions:{input:'scripts/visual.html'}}});
