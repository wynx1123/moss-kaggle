"use strict";
const assert=require("node:assert/strict");
const test=require("node:test");
const tools=require("../panel/artist_library.js");

test("TXT imports preserve artist weights and accept named tab-separated rows",()=>{
  const entries=tools.parse("\uFEFF水彩\tartist:a, (artist:b:1.2)\r\n电影\tartist:c", "artists.txt");
  assert.equal(entries[0].name,"水彩");assert.equal(entries[0].prompt,"artist:a, (artist:b:1.2)");
  assert.equal(entries[1].prompt,"artist:c");
  assert.equal(tools.parse("{{artist:a}}, [artist:b]","weighted.txt")[0].prompt,"{{artist:a}}, [artist:b]");
  assert.equal(tools.parse("{artist:a}, artist:b")[0].prompt,"{artist:a}, artist:b");
  assert.equal(tools.parse("{{artist:a}}, [[artist:b]]")[0].prompt,"{{artist:a}}, [[artist:b]]");
});
test("JSON supports exported libraries, string arrays and named maps",()=>{
  const original=tools.normalize([{name:"自定义",prompt:"a, b"}]);
  assert.deepEqual(tools.parse(JSON.stringify({format:"moss-artists/v1",entries:original})),original);
  assert.equal(tools.normalize(["artist:a"])[0].prompt,"artist:a");
  assert.equal(tools.normalize({柔和:"artist:b"})[0].name,"柔和");
});
test("artist selection applies once, can change or disable, and does not mutate the scene",()=>{
  const scene="1girl, rooftop",a={prompt:"artist:a, (artist:b:1.2)"},b={prompt:"artist:c"};
  const effective=tools.apply(scene,a);
  assert.equal(effective,"1girl, rooftop, artist:a, (artist:b:1.2)");
  assert.equal(tools.apply(effective,a),effective);
  assert.equal(tools.apply("1girl, artist:a,(artist:b:1.2), rooftop",a),"1girl, artist:a,(artist:b:1.2), rooftop");
  assert.equal(tools.apply(scene,b),"1girl, rooftop, artist:c");
  assert.equal(tools.apply(scene,null),scene);assert.equal(scene,"1girl, rooftop");
  assert.equal(tools.apply("foobar",{prompt:"foo"}),"foobar, foo");
});
test("same-name imports update the existing selection without duplicating entries",()=>{
  const old=tools.normalize([{name:"风格",prompt:"artist:a"}]);
  const next=tools.merge(old,tools.normalize([{name:"风格",prompt:"artist:b"}]));
  assert.equal(next.length,1);assert.equal(next[0].id,old[0].id);assert.equal(next[0].prompt,"artist:b");
  assert.equal(tools.normalize([{name:"风格",prompt:"a"},{name:"风格",prompt:"b"}]).length,1);
});
test("invalid and oversized imports fail with actionable errors",()=>{
  assert.throws(()=>tools.parse('{bad}',"artists.json"),/JSON/);
  assert.throws(()=>tools.normalize([{name:"风格",prompt:""}]),/不能为空/);
  assert.throws(()=>tools.normalize(["a".repeat(10001)]),/10000/);
  assert.throws(()=>tools.normalize(Array(501).fill("artist:a")),/500/);
});
