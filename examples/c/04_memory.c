// @ Title: Add up a list in memory (C)
// @ About: The list sum of 04_memory.s, written in C: the total goes into a variable in memory.
// @ Level: 2
// @ Topics: Loads and stores; Memory and addresses; C and the compiler
// @ What to watch
// @   numbers and total are global variables, so they live in SRAM, as the
// @   .data words of 04_memory.s do. Reading numbers[i] is an LDR, and
// @   total = sum is a STR. Open the Memory tab and Go to "numbers".
// @   At -O0 sum and i live on the stack too; at -Og they stay in registers.
// @
// @ Your turn (picosim checks it when the program finishes)
// @ Challenge: Add a fifth number, 50, to the list, so the total is 150. Then compare the loop at -O0 and -Og, and find the -O level that meets the Stretch goal.
// @ Expect: mem32[total] = 150
// @ Expect: mem32[numbers + 16] = 50
// @ Stretch: instructions <= 20

#include "picosim.h"

int numbers[4] = {10, 20, 30, 40};
int total;

int main(void)
{
    int sum = 0;
    for (int i = 0; i < 4; i++) {
        sum = sum + numbers[i];
    }
    total = sum;
    return 0;
}
