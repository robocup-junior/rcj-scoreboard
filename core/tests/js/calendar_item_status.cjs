// Drive the shipped command controller and observe both server-supplied status updates.
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
let status = '', subscriber, cancelled = false;
const line = {set outerHTML(value) { status = value; }};
const cancel = {dataset:{itemCmd:'cancel',url:'/cancel'},focus(){}};
const button = {focus(){}};
const reinstate = {hidden:true, dataset:{url:'/reinstate'},querySelector(){return button}};
const box = {dataset:{name:'Briefing',token:'1'}, listeners:{}, querySelector(s){if(s.includes('a[data-item-cmd="cancel"]'))return cancel;if(s.includes('form[data-item-cmd="reinstate"]'))return reinstate;return cancel}, addEventListener(k,f){this.listeners[k]=f}};
const rcj = {store(){return {subscribe(fn){subscriber=fn}}}, dialog:{ask:async()=>({ok:true,ticks:{}})}, command:async()=>{cancelled=!cancelled;subscriber({data:{item:{token:'2',cancelled},status_html:cancelled?'changed: cancelled; Discard the change':'changed: renamed; Discard the change'}});return {ok:true,message:'Saved'}},toast(){}};
const document = {readyState:'complete',querySelector(s){return s==='[data-item-box]'?box:s==='[data-status-line]'?line:null}};
vm.runInNewContext(fs.readFileSync('static/js/item_commands.js','utf8'),{document,window:{rcj},location:{},console});
(async()=>{
  box.listeners.click({target:{closest:()=>cancel},preventDefault(){}});
  await new Promise(setImmediate); await new Promise(setImmediate);
  assert.match(status,/cancelled; Discard/); assert.equal(reinstate.hidden,false);
  box.listeners.submit({target:{closest:()=>reinstate},preventDefault(){}});
  await new Promise(setImmediate); await new Promise(setImmediate);
  assert.match(status,/renamed; Discard/); assert.equal(cancel.hidden,false);
})().catch(e=>{console.error(e);process.exitCode=1});
