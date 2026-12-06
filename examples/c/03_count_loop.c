// @ Title: Count with a loop (C)
// @ About: The counting loop of 03_count_loop.s, written in C: prints 12345.
// @ Level: 2
// @ Topics: Flags and branches; C and the compiler
// @ What to watch
// @   The compiler turns the for loop into a compare (CMP) and a branch (BNE),
// @   as 03_count_loop.s does by hand. Step one C line at a time and count the
// @   instructions each line takes. Then build it at -O0, -Og and -O2: the C
// @   stays the same, the instructions and cycles do not.
// @
// @ Your turn (picosim checks it when the program finishes)
// @ Challenge: Keep the output 12345, and find the -O level that runs it in the fewest instructions.
// @ Expect: output "12345\n"
// @ Stretch: instructions <= 45

#include "picosim.h"

int main(void)
{
    for (int i = 1; i != 6; i++) {
        putchar('0' + i);
    }
    putchar('\n');
    return 0;
}
