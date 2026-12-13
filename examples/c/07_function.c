// @ Title: Call a function (C)
// @ About: The two functions of 07_function.s, written in C: prints 4 and 6.
// @ Level: 2
// @ Topics: The stack and functions; C and the compiler
// @ What to watch
// @   Each call is a BL, and each return a BX LR or a POP {PC}, as in
// @   07_function.s. The argument goes in R0 and the result comes back in R0:
// @   the same rule the hand-written version follows.
// @   At -O2 the compiler copies twice into main (it "inlines" it) and works
// @   out 2 + 2 itself: the call disappears from the instructions.
// @
// @ Your turn (picosim checks it when the program finishes)
// @ Challenge: Make it print 4 and then 8, using twice for both numbers. Then find the -O level that meets the Stretch goal, and see which calls are left at that level.
// @ Expect: output "48\n"
// @ Stretch: instructions <= 12

#include "picosim.h"

int twice(int n)
{
    return n + n;
}

void print_digit(int n)
{
    putchar('0' + n);
}

int main(void)
{
    print_digit(twice(2));
    print_digit(twice(3));
    putchar('\n');
    return 0;
}
