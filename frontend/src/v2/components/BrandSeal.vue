<script setup lang="ts">
// The brand mark: a vermilion seal cut with 汴 (Songti SC Black outline, so it never depends on installed fonts),
// the same mark the paper kite carries. A little ink wear makes it read as stamped rather than drawn.
</script>
<template>
  <svg class="v2-brand-seal" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
    <defs>
      <filter id="v2-brand-worn" x="-5%" y="-5%" width="110%" height="110%">
        <feTurbulence type="fractalNoise" baseFrequency=".55" numOctaves="2" seed="11" result="n" />
        <feColorMatrix in="n" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -22 15.5" result="m" />
        <feComposite in="SourceGraphic" in2="m" operator="in" result="c" />
        <feTurbulence type="fractalNoise" baseFrequency=".05" numOctaves="1" seed="3" result="w" />
        <feDisplacementMap in="c" in2="w" scale="1.1" />
      </filter>
    </defs>
    <g filter="url(#v2-brand-worn)">
      <rect x="3" y="3" width="42" height="42" rx="5" fill="#b23a2e" />
      <rect x="6.5" y="6.5" width="35" height="35" rx="2.5" fill="none" stroke="#fbefe0" stroke-width="1.6" />
      <g fill="#fbefe0"><path transform="translate(24 24.6) scale(.0268 -.0268) translate(-505 -355.5)" d="M506 817Q530 817 572.0 803.5Q614 790 639.0 773.0Q664 756 676.0 735.5Q688 715 688.0 686.0Q688 657 666.0 633.0Q644 609 613.5 609.0Q583 609 565.5 629.0Q548 649 551.0 674.0Q554 699 554.0 722.5Q554 746 544.5 765.5Q535 785 519.0 799.0Q503 813 503.0 815.0Q503 817 506 817ZM314 703Q314 668 290.5 647.0Q267 626 244.0 626.0Q221 626 207.5 639.5Q194 653 193 676Q190 747 124 776Q117 779 117 783Q117 791 179.5 791.0Q242 791 278.0 767.5Q314 744 314 703ZM355 573 287 331Q254 212 254.0 166.0Q254 120 262.5 79.5Q271 39 271 22Q271 -17 250.5 -40.0Q230 -63 197.5 -63.0Q165 -63 147.0 -45.5Q129 -28 129.0 -1.0Q129 26 138 53Q160 119 160.0 152.5Q160 186 142.0 206.0Q124 226 82 240Q74 243 74.0 247.5Q74 252 92.5 249.5Q111 247 129 247Q175 247 201.5 271.0Q228 295 273 416L379 699Q385 714 388.5 714.0Q392 714 392.0 708.0Q392 702 390 695L359 587Q375 585 397 585H784Q824 652 831.5 662.5Q839 673 846 673Q858 673 913.5 624.0Q969 575 969.0 563.5Q969 552 949 552H691Q685 537 664 530V438Q779 418 839.5 372.5Q900 327 900 272Q900 237 878.0 212.0Q856 187 830.0 187.0Q804 187 792.5 200.0Q781 213 776 241Q752 383 664 428V-66Q664 -78 654.0 -84.5Q644 -91 614.5 -98.5Q585 -106 553 -106Q541 -106 541 -94L543 -53Q544 -12 544 37V552H409Q389 552 373 541ZM232 472Q232 436 210.0 416.0Q188 396 165.0 396.0Q142 396 127.5 409.5Q113 423 113 444Q112 512 51 545Q41 550 41 553Q41 559 100.5 559.0Q160 559 196.0 536.5Q232 514 232 472Z"/></g>
    </g>
  </svg>
</template>
