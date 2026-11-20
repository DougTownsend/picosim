extends SceneTree
var main: Control
var n := 0
func _initialize() -> void:
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
func _process(_d: float) -> bool:
	n += 1
	if n == 30:
		print("viewport ", root.get_visible_rect().size, " window ", root.size, " scale ", root.content_scale_factor)
	return n > 45
