--!strict
-- Which descendants of a tagged Model become hitboxes (lib/CentralServer/isModelMember).
--
-- Pure module like tests/GroupHitboxTest.luau: dependencies passed in.
export type Deps = {
	isModelMember: (Instance) -> boolean,
}

export type Report = {
	failures: {string},
	checks: number,
}

local Test = {}

function Test.Run(deps: Deps): Report
	local failures: {string} = {}
	local checks = 0

	local function expect(instance: Instance, member: boolean, label: string)
		checks += 1
		if deps.isModelMember(instance) ~= member then
			table.insert(failures, `{label} should {if member then "" else "NOT "}be a hitbox of its Model`)
		end
	end

	local rig = Instance.new("Model")

	local function add(className: string, parent: Instance, canQuery: boolean?): Instance
		local instance = Instance.new(className :: any) :: Instance
		if instance:IsA("BasePart") and canQuery ~= nil then
			instance.CanQuery = canQuery
		end
		instance.Parent = parent
		return instance
	end

	expect(add("Part", rig), true, "a Part")
	expect(add("MeshPart", rig), true, "a MeshPart")
	expect(add("WedgePart", rig), false, "a WedgePart")
	expect(add("Folder", rig), false, "a Folder")

	local held = add("Model", add("Folder", rig))
	expect(add("Part", held), true, "a Part of a Model inside the Model")
	expect(add("Part", held, false), false, "a Part with CanQuery off")
	expect(add("MeshPart", held, false), false, "a MeshPart with CanQuery off")

	expect(add("Part", add("Accessory", rig)), false, "an accessory's Part")
	expect(add("Part", add("Tool", rig)), false, "a tool's Part")

	local unsolid = add("Part", rig) :: Part
	unsolid.CanCollide = false
	expect(unsolid, true, "a Part with only CanCollide off")

	rig:Destroy()

	return {failures = failures, checks = checks}
end

return Test
