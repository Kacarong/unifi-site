noVNC 1.7.0 (@novnc/novnc, MPL-2.0) 코어를 한 파일로 묶은 것. pako 는 MIT.

    npm pack @novnc/novnc@1.7.0 && tar xzf novnc-novnc-1.7.0.tgz && cd package
    printf "export { default as RFB } from './core/rfb.js';\nexport { default as keysyms } from './core/input/keysymdef.js';\nexport { default as KeyTable } from './core/input/keysym.js';\n" > entry.js
    bun build entry.js --format esm --minify --target browser --outfile novnc.min.js
